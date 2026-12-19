"""
Pydici staffing views. Http request are processed here.
@author: Sébastien Renard (sebastien.renard@digitalfox.org)
@license: AGPL v3 or newer (http://www.gnu.org/licenses/agpl-3.0.html)
"""
from datetime import date, timedelta, datetime
import csv
import json
from itertools import zip_longest, chain
import codecs
from collections import defaultdict
from math import sqrt
from io import StringIO
import locale

from django.core.cache import cache
from django.shortcuts import render, redirect
from django.http import HttpResponseRedirect, HttpResponse, Http404, HttpResponseForbidden
from django.shortcuts import get_object_or_404
from django.contrib.auth.decorators import permission_required
from django.forms.models import inlineformset_factory
from django.forms import formset_factory, ValidationError
from django.utils.translation import gettext as _
from django.urls import reverse, reverse_lazy
from django.db.models import Sum, Count, Q
from django.db.models.functions import TruncMonth
from django.db import transaction, IntegrityError
from django.utils.safestring import mark_safe
from django.utils.html import escape
from django.utils import formats
from django.views.decorators.cache import cache_page, cache_control
from django.utils.decorators import method_decorator
from django.views.generic.edit import UpdateView
from django.contrib import messages
from django.conf import settings
from django.template.loader import get_template

from django_weasyprint import WeasyTemplateView
from auditlog.models import LogEntry

from staffing.models import Staffing, Mission, PublicHoliday, Timesheet, FinancialCondition, LunchTicket, HolidayBalance
from people.models import Consultant, Subsidiary, RateObjective
from leads.models import Lead
from people.models import ConsultantProfile
from people.forms import ConsultantFilterTagForm
from people.filters import ConsultantFilter, ConsultantFilterFormHelper, ConsultantFilterInlineFormHelper
from staffing.forms import ConsultantStaffingInlineFormset, MissionStaffingInlineFormset, \
    TimesheetForm, MassStaffingForm, MissionContactsForm, StaffingForm
from core.utils import working_days, nextMonth, previousMonth, daysOfMonth, previousWeek, nextWeek, monthWeekNumber, \
    to_int_or_round, COLORS, cumulateList, user_has_feature, get_parameter, \
    get_fiscal_years_from_qs, get_fiscal_year
from core.decorator import pydici_non_public, pydici_feature, PydiciNonPublicdMixin
from core.persistent_filters import PersistentFilters
from staffing.utils import gatherTimesheetData, saveTimesheetData, saveFormsetAndLog, \
    sortMissions, holidayDays, staffingDates, time_string_for_day_percent, \
    timesheet_report_data, timesheet_report_data_grouped, check_timesheet_validity, compute_mission_consultant_rates, \
    updateHolidaysStaffing, clean_mission_price, prod_report_status_color
from staffing.forms import MissionForm, OptimiserForm, MissionOptimiserForm, MissionOptimiserFormsetHelper, HolidayBalanceForm
from staffing.optim import solve_pdc, solver_solution_format, compute_consultant_freetime, compute_consultant_rates, solver_apply_forecast
from staffing.optim import OPTIM_NEWBIE_SENIOR_LIMIT, OPTIM_SENIOR_DIRECTOR_LIMIT
from people.tasks import compute_consultant_tasks
from crm.utils import get_subsidiary_from_session
from people.utils import subcontractor_is_user
from staffing.filters import MissionFilter, MissionFilterFormHelper


TIMESTRING_FORMATTER = {
    'cycle': formats.number_format,
    'keyboard': time_string_for_day_percent
}


TIMESHEET_ACCESS_NOT_ALLOWED = 'N'
TIMESHEET_ACCESS_READ_ONLY = 'RO'
TIMESHEET_ACCESS_READ_WRITE = 'RW'


def check_user_timesheet_access(user, consultant, timesheet_month):
    """
    Check if the user is allowed to access the requested timesheet.
    Returns one of the `TIMESHEET_ACCESS_*` constants.
    """
    current_month = date.today().replace(day=1)
    timesheet_next_month = (timesheet_month + timedelta(days=40)).replace(day=1)
    ontime_editing = (current_month == timesheet_month) or (date.today() - timesheet_next_month).days <= 3

    if (user.has_perm("staffing.add_timesheet") and
            user.has_perm("staffing.change_timesheet") and
            user.has_perm("staffing.delete_timesheet")):
        return TIMESHEET_ACCESS_READ_WRITE

    try:
        trigramme = user.username.upper()
        user_consultant = Consultant.objects.get(trigramme=trigramme)
    except Consultant.DoesNotExist:
        return TIMESHEET_ACCESS_NOT_ALLOWED

    if (user_consultant.id == consultant.id or  # own timesheet
            consultant in user_consultant.team() or  # team timesheet
            (user_has_feature(user, "timesheet_subsidiary") and user_consultant.company == consultant.company)):  # subsidiary timesheet
        # A consultant can only edit timesheet on current month and few days after
        if ontime_editing:
            return TIMESHEET_ACCESS_READ_WRITE
        else:
            return TIMESHEET_ACCESS_READ_ONLY

    # User is accessing the timesheet of another user
    if user_consultant.subcontractor:
        return TIMESHEET_ACCESS_NOT_ALLOWED

    # A user with timesheet_subcontractor can manage subcontractor timesheet
    if consultant.subcontractor and user_has_feature(user, "timesheet_subcontractor"):
        if ontime_editing:
            return TIMESHEET_ACCESS_READ_WRITE
        else:
            return TIMESHEET_ACCESS_READ_ONLY

    if user_has_feature(user, "timesheet_all"):
        return TIMESHEET_ACCESS_READ_ONLY

    if user_has_feature(user, "timesheet_current_month"):
        if timesheet_month >= current_month:
            return TIMESHEET_ACCESS_READ_ONLY
        else:
            return TIMESHEET_ACCESS_NOT_ALLOWED
    else:
        return TIMESHEET_ACCESS_NOT_ALLOWED


@pydici_non_public
def missions(request, only_active=True):
    """List of missions"""
    pf = PersistentFilters(request)
    filter = MissionFilter(pf.filter_data(MissionFilter), queryset=Mission.objects.all())
    if only_active:
        data_url = reverse('staffing:active_mission_table_DT')
    else:
        data_url = reverse('staffing:all_mission_table_DT')
    return render(request, "staffing/missions.html",
                  {"all": not only_active,
                   "filter": filter,
                   "filter_form_helper": MissionFilterFormHelper(),
                   "data_url": data_url,
                   "datatable_options": ''' "columnDefs": [{ "orderable": false, "targets": [4, 8, 9] }],
                                             "order": [[0, "asc"]],
                                             "drawCallback": function( oSettings ) {htmx.process(document.body); }''',
                   "user": request.user})


@pydici_non_public
def mission_home(request, mission_id):
    """Home page of mission description - this page loads all others mission sub-pages"""
    try:
        mission = Mission.objects.get(id=mission_id)
    except Mission.DoesNotExist:
        raise Http404
    return render(request, 'staffing/mission.html',
                  {"mission": mission,
                   "enable_doc_tab": bool(settings.DOCUMENT_PROJECT_PATH),
                   "user": request.user})


@pydici_non_public
def mission_consultants(request, mission_id):
    mission = Mission.objects.get(id=mission_id)
    objective_dates, rates = compute_mission_consultant_rates(mission)
    return render(request, "staffing/mission_consultants.html",
                  {"mission": mission,
                   "objective_dates": objective_dates,
                   "rates": rates})


@pydici_non_public
@cache_control(no_store=True)
def mission_staffing(request, mission_id):
    """Edit mission staffing"""
    if (request.user.has_perm("staffing.add_staffing") and
        request.user.has_perm("staffing.change_staffing") and
        request.user.has_perm("staffing.delete_staffing")):
        readOnly = False
    else:
        readOnly = True

    if not request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest':
        # This view should only be accessed by ajax request. Redirect lost users
        return redirect("staffing:mission_home", mission_id)

    StaffingFormSet = inlineformset_factory(Mission, Staffing,
                                            formset=MissionStaffingInlineFormset,
                                            form=StaffingForm,
                                            fields="__all__")
    mission = Mission.objects.get(id=mission_id)
    if request.method == "POST":
        if readOnly:
            # Readonly users should never go here !
            return HttpResponseRedirect(reverse("core:forbidden"))
        formset = StaffingFormSet(request.POST, instance=mission)
        if formset.is_valid():
            try:
                saveFormsetAndLog(formset, request)
                formset = StaffingFormSet(instance=mission)  # Recreate a new form for next update
            except IntegrityError:
                # Corner case with temporary constraint violation as database does not support deferred constraints
                formset.management_form.add_error("", _("Duplicate data error"))
    else:
        formset = StaffingFormSet(instance=mission)  # An unbound form

    # flush mission cache
    cache.delete("Mission.forecasted_work%s" % mission.id)
    cache.delete("Mission.done_work%s" % mission.id)

    return render(request, 'staffing/mission_staffing.html',
                  {"formset": formset,
                   "mission": mission,
                   "remaining": mission.remaining(mode="target"),
                   "read_only": readOnly,
                   "staffing_dates": staffingDates(),
                   "current_month": datetime.today().strftime("%Y%m"),
                   "user": request.user})


@pydici_non_public
@pydici_feature("staffing")
@cache_control(no_store=True)
def consultant_staffing(request, consultant_id):
    """Edit consultant staffing"""
    consultant = Consultant.objects.get(id=consultant_id)

    if not (request.user.has_perm("staffing.add_staffing") and
            request.user.has_perm("staffing.change_staffing") and
            request.user.has_perm("staffing.delete_staffing")):
        # Only forbid access if the user try to edit someone else staffing
        if request.user.username.upper() != consultant.trigramme:
            return HttpResponseRedirect(reverse("core:forbidden"))

    StaffingFormSet = inlineformset_factory(Consultant, Staffing,
                                            form=StaffingForm,
                                            formset=ConsultantStaffingInlineFormset, fields="__all__")

    if request.method == "POST":
        formset = StaffingFormSet(request.POST, instance=consultant)
        if formset.is_valid():
            try:
                saveFormsetAndLog(formset, request)
                formset = StaffingFormSet(instance=consultant)  # Recreate a new form for next update
                compute_consultant_tasks.delay(consultant.id)  # update consultant tasks
            except IntegrityError:
                # Corner case with temporary constraint violation as database does not support deferred constraints
                formset.management_form.add_error("", _("Duplicate data error"))
    else:
        formset = StaffingFormSet(instance=consultant)  # An unbound form

    return render(request, 'staffing/consultant_staffing.html',
                  {"formset": formset,
                   "consultant": consultant,
                   "staffing_dates": staffingDates(),
                   "current_month": datetime.today().strftime("%Y%m"),
                   "user": request.user})


@pydici_non_public
def consultant_missions(request, only_active=True, consultant_id=None):
    """List of current consultant mission"""
    consultant = Consultant.objects.get(id=consultant_id)
    if not subcontractor_is_user(consultant, request.user):
        # subcontractor cannot see other people page
        return HttpResponseRedirect(reverse("core:forbidden"))

    if only_active:
        data_url = reverse('staffing:consultant_active_mission_table_DT', args=(consultant_id,))
    else:
        data_url = reverse('staffing:consultant_all_mission_table_DT', args=(consultant_id,))

    return render(request, "staffing/_mission_table.html",
                  {"all": not only_active,
                   "consultant": consultant,
                   "data_url": data_url,
                   "datatable_options": ''' "columnDefs": [{ "orderable": false, "targets": [4, 8, 9] }],
                                            "order": [[3, "asc"]],
                                            "drawCallback": function( oSettings ) {htmx.process(document.body); }
                                            ''',
                   "user": request.user})


@pydici_non_public
def lead_missions(request, lead_id, mission_id=None):
    """List of missions for a lead and inline mission price update"""
    lead = get_object_or_404(Lead, pk=lead_id)
    error = None
    if mission_id:
        editable_mission = get_object_or_404(Mission, pk=mission_id)
    else:
        editable_mission = None
    edit = True
    if request.method == "POST" and editable_mission:
        if user_has_feature(request.user, "staffing"):
            try:
                value = clean_mission_price(editable_mission, float(request.POST["price"]))
                editable_mission.price = value
                editable_mission.save()
                edit = False
            except ValueError as e:
                error = str(e)
            except ValidationError as e:
                error = e.message
        else:
            error = _("You don't have the right to update mission price")

    return render(request, "staffing/_lead_missions.html", {"lead": lead, "edit": edit, "editable_mission": editable_mission, "error": error})

@pydici_non_public
@pydici_feature("staffing_mass")
@cache_control(no_cache=True)
def mass_staffing(request):
    """Massive staffing form"""
    staffing_dates = [(i, formats.date_format(i, format="YEAR_MONTH_FORMAT")) for i in staffingDates(format="datetime", n=24)]
    now = datetime.now().replace(microsecond=0)  # Remove useless microsecond that pollute form validation in callback
    subsidiary = get_subsidiary_from_session(request)
    if request.method == 'POST':  # If the form has been submitted...
        form = MassStaffingForm(request.POST, staffing_dates=staffing_dates)
        if form.is_valid():  # All validation rules pass
            # Process the data in form.cleaned_data
            consultants = []
            if form.cleaned_data["all_consultants"]:
                # Get all active, non subcontractors consultants
                consultants = Consultant.objects.filter(active=True, subcontractor=False)
                if subsidiary:
                    consultants = consultants.filter(company=subsidiary)
            if form.cleaned_data["profiles"]:
                consultants = Consultant.objects.filter(active=True, profil__in=form.cleaned_data["profiles"])
                if subsidiary:
                    consultants = consultants.filter(company=subsidiary)
            if form.cleaned_data["consultants"]:
                # Use selected consultants only
                consultants = form.cleaned_data["consultants"]
            for mission in form.cleaned_data["missions"]:
                for consultant in consultants:
                    for staffing_date in form.cleaned_data["staffing_dates"]:
                        staffing_date = date(*[int(i) for i in staffing_date.split("-")])
                        if mission.start_date and staffing_date < mission.start_date.replace(day=1):
                            messages.add_message(request, messages.INFO, _(
                                "Staffing has been ignored for mission %(mission_name)s because %(staffing_date)s is before mission start (%(start_date)s)") % {
                                    "mission_name": mission.short_name(),
                                    "staffing_date": staffing_date,
                                    "start_date": mission.start_date})
                            continue
                        if mission.end_date and staffing_date > mission.end_date:
                            messages.add_message(request, messages.INFO, _(
                                "Staffing has been ignored for mission %(mission_name)s because %(staffing_date)s is after mission end (%(end_date)s)") % {
                                    "mission_name": mission.short_name(),
                                    "staffing_date": staffing_date,
                                    "end_date": mission.end_date})
                            continue

                        staffing, created = Staffing.objects.get_or_create(consultant=consultant,
                                                                           mission=mission,
                                                                           staffing_date=staffing_date,
                                                                           defaults={"consultant": consultant,
                                                                                     "mission": mission,
                                                                                     "staffing_date": staffing_date})
                        staffing.charge = form.cleaned_data["charge"]
                        staffing.comment = form.cleaned_data["comment"]
                        staffing.update_date = now
                        staffing.last_user = str(request.user)
                        staffing.save()
            # Redirect to self to display a new unbound form
            messages.add_message(request, messages.INFO, _("Staffing has been updated"))

            if "mission" in request.GET:
                # Redirect to mission staffing if we have been called from it
                return HttpResponseRedirect(reverse("staffing:mission_home" , args=[request.GET.get("mission")])+"#goto_tab-staffing")
            else:
                # Redirect to self to display a new unbound form
                return HttpResponseRedirect(reverse("staffing:mass_staffing"))
    else:
        # An unbound form
        if "mission" in request.GET:
            charge = 1
            months = []
            mission = Mission.objects.get(id=request.GET["mission"])
            rates = [i[0] for i in mission.consultant_rates().values()]
            remaining = mission.remaining()
            avg_rate = (sum(rates) / (len(rates) or 1) / 1000) or 1  # default to 1K€ per day
            days = int(remaining / avg_rate)
            if remaining > 0:
                duration = sqrt(days / 20) * 2  # Guess duration with square root of man.month charge as a max. Take the double for safety
                charge = remaining / avg_rate / duration / (len(rates) or 1)
                months = [i[0] for i in staffing_dates[0:int(duration)]]
            form = MassStaffingForm(staffing_dates=staffing_dates, initial={"missions": [mission,], "consultants": mission.consultants(),
                                                                            "charge": int(charge), "staffing_dates": months})
        else:
            form = MassStaffingForm(staffing_dates=staffing_dates)

    return render(request, "staffing/mass_staffing.html",
                  {"form": form,
                   "staffing_dates": staffing_dates})


@pydici_non_public
@transaction.atomic
@pydici_feature("staffing_mass")
def mission_staffing_shift(request, shift, mission_id, ):
    """Shift forecasted mission staffing by "shift" months"""
    #TODO: for now, only 1 month shift is considered.
    mission = Mission.objects.get(id=mission_id)

    staffings = Staffing.objects.filter(mission=mission, staffing_date__gte=date.today().replace(day=1)).order_by("-staffing_date")
    for staffing in staffings:
        if mission.end_date and nextMonth(staffing.staffing_date) > mission.end_date:
            messages.add_message(request, messages.WARNING,
                                 _("Staffing has been ignored for mission %(mission_name)s because %(staffing_date)s is after mission end (%(end_date)s)") % {
                                     "mission_name": mission.short_name(),
                                     "staffing_date": staffing.staffing_date,
                                     "end_date": mission.end_date
                                 })
            continue
        staffing.staffing_date = nextMonth(staffing.staffing_date)
        staffing.last_user = str(request.user)
        staffing.update_date = datetime.now().replace(microsecond=0)
        staffing.save()
    messages.add_message(request, messages.INFO, _("Staffing has been shifted by %s month") % shift)

    return HttpResponseRedirect(reverse("staffing:mission_home", args=[mission.id])+"#goto_tab-staffing")

@pydici_non_public
@pydici_feature("staffing_mass")
def pdc_review(request, year=None, month=None):
    """PDC overview
    @param year: start date year. None means current year
    @param year: start date year. None means current month,
    Request option parameters:
    - n_month: number of month to display in forceast
    - projection: projection mode (nonce, balanced, full) used to filter still-not-won leads
    - consultant filters"""

    # Various projections modes. Value is ("short name", "description")
    projections = {"none": (_("Won"), _("Only consider won leads for staffing forecasting")),
                   "balanced": (_("Balanced"), _(u"Add missions forcecast staffing even if still not won with a ponderation based on the mission won probability")),
                   "full": (_("Full"), _("Add missions forcecast staffing even if still not won without any ponderation. All forecast is considered."))}

    # Group by modes. Value is label
    groups = {"manager": _("Manager"),
              "level": _("Profil")}

    n_month = 4  # Default number of month to display
    if "n_month" in request.GET:
        try:
            n_month = int(request.GET["n_month"])
            n_month = min(n_month, 12)
            n_month = max(n_month, 2)
        except ValueError:
            pass

    pf = PersistentFilters(request, page="pdcreview")

    projection = pf.param("projection", "balanced", ("none", "balanced", "full"))
    groupby = pf.param("groupby", "manager", tuple(groups))

    tags = None
    if "tag" in request.GET:
        tags = [int(i) for i in request.GET.getlist("tag")]

    wished_tags = None
    if "wish-tag" in request.GET:
        wished_tags = [int(i) for i in request.GET.getlist("wish-tag")]

    if year and month:
        start_date = date(int(year), int(month), 1)
    else:
        start_date = date.today()
        start_date = start_date.replace(day=1)  # We use the first day to represent month

    consultant_staffing = {}  # staffing data per month and per consultant
    total = {}  # total staffing data per month
    rates = []  # staffing rates per month
    available_month = {}  # available working days per month
    months = []  # list of month to be displayed
    consultant_clients = {}  # Current consultant clients

    month = start_date
    for i in range(n_month):
        months.append(month)
        month = nextMonth(month)

    previous_slice_date = start_date - timedelta(days=(28 * n_month))
    next_slice_date = start_date + timedelta(days=(31 * n_month))

    # Initialize total dict and available dict
    holidays_days = PublicHoliday.objects.all().values_list("day", flat=True)
    for month in months:
        total[month] = {"prod": 0, "unprod": 0, "holidays": 0, "available": 0, "total": 0}
        available_month[month] = working_days(month, holidays_days)

    # Filter consultants
    filter = ConsultantFilter(pf.filter_data(ConsultantFilter), queryset=Consultant.objects.filter(active=True, productive=True), request=request)

    consultants = filter.qs
    if tags:
        for tag in tags:
            consultants = consultants.filter(tagged_items__tag__id=tag, tagged_items__nature="1_KNOWLEDGE")
        tag_form = ConsultantFilterTagForm(initial={"tag": tags})
    else:
        tag_form = ConsultantFilterTagForm()
    if wished_tags:
        for tag in wished_tags:
            consultants = consultants.filter(tagged_items__tag__id=tag, tagged_items__nature="2_WISH")
        wished_tag_form = ConsultantFilterTagForm(initial={"tag": wished_tags}, prefix="wish")
    else:
        wished_tag_form = ConsultantFilterTagForm(prefix="wish")

    # Get consultants staffing
    staffings = Staffing.objects.filter(consultant__in=consultants)
    staffings = staffings.filter(staffing_date__gte=months[0], staffing_date__lte=months[-1])

    if projection in ("balanced", "full"):
        # Only exclude null (0%) mission
        staffings = staffings.filter(mission__probability__gt=0)
    else:
        # Only keep 100% mission
        staffings = staffings.filter(mission__probability=100)

    staffings = staffings.order_by("consultant", "staffing_date")
    staffings = staffings.prefetch_related("consultant__staffing_manager")
    staffings = staffings.prefetch_related("mission__lead__client__organisation__company")
    consultants = consultants.prefetch_related("staffing_manager")

    consultant = None
    month = None
    missions = set()
    prod = []
    unprod = []
    holidays = []
    # Iterate on staffing. Chain None as a flag for last loop to compute total
    for staffing in chain(staffings, [None]):
        if month is None or staffing is None or month != staffing.staffing_date or consultant != staffing.consultant:
            # compute total for previous month and this consultant
            if month or (staffing is None and consultant): # at first loop, no total to compute. Last loop, current_staffing is None
                prod = sum(prod)
                unprod = sum(unprod)
                holidays = sum(holidays)
                prod_round = to_int_or_round(prod)
                unprod_round = to_int_or_round(unprod)
                holidays_round = to_int_or_round(holidays)
                available = available_month[month] - (prod + unprod + holidays)
                available_displayed = to_int_or_round(available_month[month] - (prod_round + unprod_round + holidays_round))
                consultant_staffing[consultant][month] = [prod_round, unprod_round, holidays_round, available_displayed]
                total[month]["prod"] += prod
                total[month]["unprod"] += unprod
                total[month]["holidays"] += holidays
                total[month]["available"] += available
                total[month]["total"] += available_month[month]

        if consultant and (staffing is None or consultant != staffing.consultant):
            # end of line data for consultant - add client synthesis
            consultant_clients[consultant] = set([m.lead.client.organisation.company for m in list(missions) if m.lead is not None])
            missions = set()

        if staffing is None:  # last month of last consultant. Exit loop
            break

        if consultant is None or consultant != staffing.consultant:
            # Switch to new consultant and reset month
            consultant = staffing.consultant
            month = None
            if consultant not in consultant_staffing:
                consultant_staffing[consultant] = {}

        if month != staffing.staffing_date:
            # Switch to new month
            month = staffing.staffing_date
            prod = []
            unprod = []
            holidays = []

        # Do staffing computation
        nature = staffing.mission.nature
        if nature == "PROD":
            missions.add(staffing.mission)  # Store prod missions for this consultant
            if projection == "full":
                prod.append(staffing.charge)
            else:
                prod.append(staffing.charge * staffing.mission.probability / 100)
        elif nature == "NONPROD":
            if projection == "full":
                unprod.append(staffing.charge)
            else:
                unprod.append(staffing.charge * staffing.mission.probability / 100)
        elif nature == "HOLIDAYS":
            if projection == "full":
                holidays.append(staffing.charge)
            else:
                holidays.append(staffing.charge * staffing.mission.probability / 100)

    # Format consultant lines, fill holes with zero data, adjust available total and add client/company list
    data = []
    for consultant in consultants:
        if consultant not in consultant_staffing:
            consultant_staffing[consultant] = {}
    for consultant, staffing in consultant_staffing.items():
        consultant_data = []
        for month in months:
            consultant_data.append(staffing.get(month, [0, 0, 0, available_month[month]]))
            if month not in staffing:
                # Adjust available total as we fill a hole
                total[month]["available"] += available_month[month]
                total[month]["total"] += available_month[month]
        client_list = ", ".join(["<a href='%s'>%s</a>" %
                                 (reverse("crm:company_detail", args=[c.id]), escape(c)) for c in
                                 consultant_clients.get(consultant, [])])
        client_list = mark_safe("<div class='d-none d-sm-table-cell'>%s</div>" % client_list)
        consultant_data.append([client_list])
        data.append([consultant, consultant_data])

    # Compute indicator rates
    for month in months:
        rate = []
        ndays = len(consultant_staffing) * available_month[month]  # Total days for this month
        for indicator in ("prod", "unprod", "holidays", "available"):
            if ndays == 0:  # no data...
                if indicator == "available":
                    rate.append(100.0)
                else:
                    rate.append(0)
            else:
                if indicator == "holidays":
                    rate.append(100.0 * total[month][indicator] / ndays)
                else:
                    rate.append(100.0 * total[month][indicator] / (ndays - total[month]["holidays"]))
        rates.append(list(map(to_int_or_round, rate)))

    # Format total dict into list
    total = list(total.items())
    total.sort(key=lambda x: x[0])  # Sort according date
    # Remove date, and transform dict into ordered list:
    total = [(to_int_or_round(i[1]["prod"]),
            to_int_or_round(i[1]["unprod"]),
            to_int_or_round(i[1]["holidays"]),
            to_int_or_round(i[1]["total"] - (to_int_or_round(i[1]["prod"]) + to_int_or_round(i[1]["unprod"]) + to_int_or_round(i[1]["holidays"])))) for i in total]

    # Order staffing list
    data.sort(key=lambda x: x[0].name)  # Sort by name
    if groupby == "manager":
        data.sort(key=lambda x: str(x[0].staffing_manager))  # Sort by staffing manager
    else:
        data.sort(key=lambda x: (x[0].profil.level, x[0].profil.id))  # Sort by level

    return render(request, "staffing/pdc_review.html",
                  {"staffing": data,
                   "months": months,
                   "total": total,
                   "rates": rates,
                   "user": request.user,
                   "projection": projection,
                   "projection_label": projections[projection][0],
                   "projections": projections,
                   "previous_slice_date": previous_slice_date,
                   "next_slice_date": next_slice_date,
                   "start_date": start_date,
                   "groupby": groupby,
                   "groupby_label": groups[groupby],
                   "groups": groups,
                   "filter": filter,
                   "filter_form_helper": ConsultantFilterInlineFormHelper(),
                   "tag_form": tag_form,
                   "wished_tag_form": wished_tag_form,})


@pydici_non_public
@pydici_feature("staffing_mass")
@cache_page(10)
def pdc_detail(request, consultant_id, staffing_date):
    """Display detail of consultant staffing for this month"""
    try:
        consultant = Consultant.objects.get(id=consultant_id)
    except Consultant.DoesNotExist:
        raise Http404
    try:
        month = date(int(staffing_date[0:4]), int(staffing_date[4:6]), 1)
    except (ValueError, IndexError):
        raise Http404

    staffings, total, available = consultant.monthly_staffing(month)

    return render(request, "staffing/pdc_detail.html",
                  {"staffings": staffings,
                   "total": total,
                   "available": available,
                   "user": request.user})


@pydici_non_public
@pydici_feature("reports")
def prod_report(request, year=None, month=None):
    """Report production by each people and team for each month"""
    months = []
    n_month = 5
    tooltip_template = get_template("staffing/_consultant_prod_tooltip.html")
    status_mode = request.GET.get("status_mode", "detailed")
    # Query string without status_mode, to keep other filters when switching status mode
    status_toggle_params = request.GET.copy()
    status_toggle_params.pop("status_mode", None)

    pf = PersistentFilters(request)
    filter = ConsultantFilter(pf.filter_data(ConsultantFilter), queryset=Consultant.objects.filter(active=True, productive=True), request=request)

    all_status = {"ok": "#43E707",
                  "ko": "#E76F6F",
                  "ok_but_daily_rate": "#CCE7B2",
                  "ok_but_prod_date": "#A2E774",
                  "ko_but_daily_rate": "#E7E36D",
                  "ko_but_prod_date": "#F99E9E"}

    # Get time frame
    if year and month:
        end_date = date(int(year), int(month), 1)
        if end_date > date.today():
            end_date = date.today().replace(day=1)
    else:
        end_date = date.today().replace(day=1)

    start_date = (end_date - timedelta(30 * n_month)).replace(day=1)

    current_date = start_date
    while current_date < end_date:
        current_date = nextMonth(current_date)
        months.append(current_date)

    previous_slice_date = end_date - timedelta(days=(28 * n_month))
    next_slice_date = end_date + timedelta(days=(31 * n_month))

    # Filter on scope
    consultants = filter.qs.filter(timesheet__working_date__gte=start_date).distinct().select_related("staffing_manager")

    holidays_days = PublicHoliday.objects.filter(day__gte=start_date, day__lte=nextMonth(end_date)).values_list("day", flat=True)
    data = []
    total_done = {}
    total_forecasted = {}
    delta_daily_rate = {}
    delta_prod_rate = {}
    delta_missing_data = {}

    for month in months:
        total_done[month] = total_forecasted[month] = delta_prod_rate[month] = delta_daily_rate[month] = delta_missing_data[month] = 0

    for consultant in consultants:
        consultant_data = []
        for month in months:
            upperBound = min(date.today(), nextMonth(month))
            month_days = working_days(month, holidays=holidays_days, upToToday=True)
            timesheets = Timesheet.objects.filter(consultant=consultant,
                                                  charge__gt=0,
                                                  working_date__gte=month,
                                                  working_date__lt=upperBound)
            consultant_days = dict(timesheets.values_list("mission__nature").order_by("mission__nature").annotate(Sum("charge")))

            try:
                daily_rate_obj = consultant.get_rate_objective(working_date=month, rate_type="DAILY_RATE").rate
                prod_rate_obj = float(
                    consultant.get_rate_objective(working_date=month, rate_type="PROD_RATE").rate) / 100
                forecast = daily_rate_obj * prod_rate_obj * (month_days - consultant_days.get("HOLIDAYS",0))
            except AttributeError:
                prod_rate_obj = daily_rate_obj = forecast = 0  # At least one rate objective is missing
            turnover = consultant.get_turnover(month, upperBound)
            if turnover == 0 and not consultant.active:
                forecast = 0  # Remove forecast for consultant that leave during the period
            try:
                prod_rate = consultant_days.get("PROD", 0) / (consultant_days.get("PROD", 0) + consultant_days.get("NONPROD", 0))
            except ZeroDivisionError:
                prod_rate = 0
            if consultant_days.get("PROD", 0) > 0:
                daily_rate = turnover / consultant_days["PROD"]
            else:
                daily_rate = 0
            if status_mode == "gradient":
                if forecast > 0:
                    status = prod_report_status_color(turnover / forecast)
                elif turnover > 0:
                    status = all_status["ok"]
                else:
                    status = "#A2E774"  # no objective and no done: at the objective
            else:
                if turnover >= forecast:
                    if prod_rate < prod_rate_obj:
                        status = all_status["ok_but_prod_date"]
                    elif daily_rate < daily_rate_obj:
                        status = all_status["ok_but_daily_rate"]
                    else:
                        status = all_status["ok"]
                else:
                    if prod_rate >= prod_rate_obj:
                        status = all_status["ko_but_prod_date"]
                    elif daily_rate >= daily_rate_obj:
                        status = all_status["ko_but_daily_rate"]
                    else:
                        status = all_status["ko"]

            total_done[month] += turnover
            total_forecasted[month] += forecast
            if consultant_days.get("PROD", 0) > 0:
                consultant_delta_daily_rate = (daily_rate - daily_rate_obj) * consultant_days.get("PROD", 0)
            else:
                consultant_delta_daily_rate = 0
            consultant_delta_prod_rate = (prod_rate - prod_rate_obj) * daily_rate_obj * (month_days - consultant_days.get("HOLIDAYS", 0))
            consultant_missing_data = forecast - turnover + consultant_delta_prod_rate + consultant_delta_daily_rate
            if turnover == 0 and not consultant.active:
                consultant_delta_prod_rate = consultant_delta_daily_rate = consultant_missing_data = 0
            delta_missing_data[month] += consultant_missing_data
            delta_daily_rate[month] += consultant_delta_daily_rate
            delta_prod_rate[month] += consultant_delta_prod_rate
            tooltip = tooltip_template.render({"daily_rate": daily_rate, "daily_rate_obj": daily_rate_obj,
                                               "prod_rate": prod_rate * 100, "prod_rate_obj": prod_rate_obj * 100,
                                               "prod_rate_delta": int(consultant_delta_prod_rate),
                                               "daily_rate_delta": int(consultant_delta_daily_rate)})
            # For each month : [status, [turnover, forecast ]]
            consultant_data.append([status, tooltip, [formats.number_format(int(turnover)),
                                                      formats.number_format(int(forecast))]])

        data.append([consultant, consultant_data])

    # Add total
    total_data = []
    for month in months:
        forecast = total_forecasted.get(month, 0)
        turnover = total_done.get(month, 0)
        if forecast > turnover:
            status = all_status["ko"]
        else:
            status = all_status["ok"]
        total_data.append([status, "", [formats.number_format(int(turnover)), formats.number_format(int(forecast))]])
    data.append([None, total_data])

    # Prepare Delta data that will be appended
    delta_data = []
    for title, delta_rate in ((_("Prod rate delta"), delta_prod_rate),
                             (_("Daily rate delta"), delta_daily_rate)):
        delta_line_data = []
        for month in months:
            if delta_rate[month] > 0:
                status = all_status["ok"]
            else:
                status = all_status["ko"]
            delta_line_data.append([status, "", [formats.number_format(int(delta_rate[month])), "-"]])
        delta_data.append([title, delta_line_data])
    # Add missing data
    missing_line_data = []
    for month in months:
        missing_data = int(delta_missing_data[month])
        if missing_data == 0:
            status = all_status["ok"]
        else:
            status = all_status["ko"]
        missing_line_data.append([status, "", [formats.number_format(missing_data), "-"]])
    delta_data.append([_("Missing timesheet"), missing_line_data])

    # Prepare graph data
    graph_data = [["x"] + [m.isoformat() for m in months],
                  ["prod_rate_delta"] + [int(i) for i in delta_prod_rate.values()],
                  ["daily_rate_delta"] + [int(i) for i in delta_daily_rate.values()],
                  ["objective_delta"] + [int(i+j) for i, j in zip(delta_daily_rate.values(), delta_prod_rate.values())],
                  ]


    return render(request, "staffing/prod_report.html",
                  {"data": data,
                   "delta_data": delta_data,
                   "graph_data": graph_data,
                   "months": months,
                   "end_date": end_date,
                   "previous_slice_date": previous_slice_date,
                   "next_slice_date": next_slice_date,
                   "filter": filter,
                   "filter_form_helper": ConsultantFilterFormHelper(),
                   "status_mode": status_mode,
                   "status_toggle_params": status_toggle_params})


@pydici_non_public
@pydici_feature("reports")
def fixed_price_missions_report(request):
    """Report current fixed price mission margin"""
    data = []

    missions = Mission.objects.filter(active=True, nature="PROD", billing_mode="FIXED_PRICE", lead__state="WON")

    subsidiary = get_subsidiary_from_session(request)

    # Filter on subsidiary
    if subsidiary:
        missions = missions.filter(subsidiary=subsidiary)

    for mission in missions.select_related():
        current_remaining = round(mission.remaining(), 1)
        target_remaining = round(mission.remaining(mode="target"), 1)
        margin = round(sum(mission.objectiveMargin().values()) / 1000 + target_remaining, 1)
        data.append((mission, round(mission.done_work_k()[1],1), current_remaining, target_remaining, margin))

    return render(request, "staffing/fixed_price_report.html",
                  {"data": data })


@pydici_non_public
@pydici_feature("staffing")
def deactivate_mission(request, mission_id):
    """Deactivate the given mission. Fragment for htmx call"""
    try:
        mission = Mission.objects.get(id=mission_id)
        mission.active = False
        mission.save()
        return HttpResponse(_("mission archived"))
    except Mission.DoesNotExist:
        return HttpResponse(_("mission not found"))


@cache_control(no_store=True)
def consultant_timesheet(request, consultant_id, year=None, month=None, timesheet_view=None):
    """Consultant timesheet"""
    validation_error = None
    price_updated_missions = []
    staffings_updated = []
    # We use the first day to represent month
    if year and month:
        month = date(int(year), int(month), 1)
    else:
        month = date.today().replace(day=1)

    timesheet_view_user_preference = timesheet_view
    # if no view type has been manually selected
    if not timesheet_view:
        # get user timesheet view preference cookie
        timesheet_view = request.COOKIES.get('timesheetViewUserPreference')
        if not timesheet_view:
            # check device type user cookie, otherwise use default value 'inline'
            timesheet_view = 'calendar' if request.COOKIES.get('deviceType') and  request.COOKIES.get('deviceType') == 'mobile' else 'inline'

    week = timesheet_view.split("_")[1] if timesheet_view and timesheet_view.startswith("week_") else None

    if week:
        week = int(week)

    if date.today().replace(day=1) == month:
        today = datetime.today().day
    else:
        today = 0

    forecastTotal = {}  # forecast charge (value) per mission (key is mission.id)
    days = daysOfMonth(month, week=week)  # List of days in month

    if week:
        previous_date = previousWeek(days[0])
        next_date = nextWeek(days[0])
        previous_week = monthWeekNumber(previous_date)
        next_week = monthWeekNumber(next_date)
    else:
        previous_date = (month - timedelta(days=5)).replace(day=1)
        next_date = (month + timedelta(days=40)).replace(day=1)
        previous_week = 0
        next_week = 0

    notAllowed = HttpResponseRedirect(reverse("core:forbidden"))

    consultant = Consultant.objects.get(id=consultant_id)

    access = check_user_timesheet_access(request.user, consultant, month)

    if access == TIMESHEET_ACCESS_NOT_ALLOWED:
        return notAllowed
    readOnly = access == TIMESHEET_ACCESS_READ_ONLY

    staffings = Staffing.objects.filter(consultant=consultant)
    staffings = staffings.filter(staffing_date=month)
    for staffing in staffings.select_related("mission"):
        if staffing.mission.id in forecastTotal:
            forecastTotal[staffing.mission.id] += staffing.charge
        else:
            forecastTotal[staffing.mission.id] = staffing.charge

    # Missions always displayed
    missions_always_displayed = Mission.objects.filter(always_displayed=True, active=True)
    missions_always_displayed = missions_always_displayed.filter(Q(start_date__isnull=True) | Q(start_date__lt=nextMonth(month)))
    missions_always_displayed = missions_always_displayed.filter(Q(end_date__isnull=True) | Q(end_date__gte=month))

    # Missions with already defined timesheet or forecasted for this month or mission always displayed
    missions = set(list(consultant.forecasted_missions(month=month).select_related("lead__client__organisation__company")) +
                   list(consultant.timesheet_missions(month=month).select_related("lead__client__organisation__company")) +
                   list(missions_always_displayed))
    missions = sortMissions(missions)

    # Add zero forecast for mission with active timesheet but no more forecast
    for mission in missions:
        if mission.id not in forecastTotal:
            forecastTotal[mission.id] = 0

    if "csv" in request.GET:
        return consultant_csv_timesheet(request, consultant, days, month, missions)

    timesheetData, timesheetTotal, warning = gatherTimesheetData(consultant, missions, month)

    holiday_days = holidayDays(month=month)

    # Shrink warning list to given week if week number is given
    if week:
        warning = warning[days[0].day - 1:days[-1].day]

    if request.method == 'POST':  # If the form has been submitted...
        if readOnly:
            # We should never go here as validate button is not displayed when read only...
            # This is just a security control
            return HttpResponseRedirect(reverse("core:forbidden"))
        form = TimesheetForm(request.POST, days=days, missions=missions, holiday_days=holiday_days, showLunchTickets=not consultant.subcontractor,
                             forecastTotal=forecastTotal, timesheetTotal=timesheetTotal, warning=warning, timesheet_view=timesheet_view)
        if form.is_valid():  # All validation rules pass
            with transaction.atomic():
                sid = transaction.savepoint()
                # Process the data in form.cleaned_data
                saveTimesheetData(consultant, month, form.cleaned_data, timesheetData)
                staffings_updated = updateHolidaysStaffing(consultant, month, missions, request.user)
                # Need to update forecastTotal
                for mission, previous_charge, next_charge in staffings_updated:
                    forecastTotal[mission.id] = next_charge
                validation_error = check_timesheet_validity(missions, consultant, month)
                if validation_error:
                    transaction.savepoint_rollback(sid)
                    staffings_updated = [] # cleanup to avoid useless user warning
                else:  # No violations, we can commit
                    transaction.savepoint_commit(sid)
                    compute_consultant_tasks.delay(consultant.id)  # update self tasks after timesheet update
                # Recreate a new form for next update and compute again totals
                timesheetData, timesheetTotal, warning = gatherTimesheetData(consultant, missions, month)
                form = TimesheetForm(days=days, missions=missions, holiday_days=holiday_days, showLunchTickets=not consultant.subcontractor,
                                 forecastTotal=forecastTotal, timesheetTotal=timesheetTotal, initial=timesheetData, warning=warning, timesheet_view=timesheet_view)
    else:
        # An unbound form
        form = TimesheetForm(days=days, missions=missions, holiday_days=holiday_days, showLunchTickets=not consultant.subcontractor,
                             forecastTotal=forecastTotal, timesheetTotal=timesheetTotal, initial=timesheetData, warning=warning, timesheet_view=timesheet_view)

    # Compute workings days of this month and compare it to declared days
    wDays = working_days(month, holiday_days)
    wDaysBalance = wDays - (sum(timesheetTotal.values()) - timesheetTotal["ticket"])

    # Gather holiday balances information
    holidays_info = []
    if month >= date.today().replace(day=1): # don't try to estimate past balance
        for holiday_balance in HolidayBalance.objects.filter(consultant=consultant):
            balance = holiday_balance.forecast_balance(month)
            # Set negative balance to 0 as excess as already computed in downstream balances if any
            if holiday_balance.balance_type.downstream_balance_type.count() > 0:
                balance = max(0, balance)
            # Estimate forecasted holidays
            forecasted_holidays = Timesheet.objects.filter(consultant=consultant, working_date__gte=nextMonth(month),
                mission__in=holiday_balance.balance_type.missions.all()).aggregate(Sum('charge'))['charge__sum'] or 0
            if holiday_balance.balance_type.upstream_balance_type:
                forecasted_holidays = 0 # Don't count twice.

            holidays_info.append((holiday_balance.balance_type, balance, holiday_balance.balance_date, forecasted_holidays))


    previous_date_enabled = check_user_timesheet_access(request.user, consultant, previous_date.replace(day=1)) != TIMESHEET_ACCESS_NOT_ALLOWED

    if request.method == "POST":
        for mission in missions:
            # flush mission cache
            cache.delete("Mission.forecasted_work%s" % mission.id)
            cache.delete("Mission.done_work%s" % mission.id)
            if mission.management_mode == "ELASTIC":
                # Adjust mission and lead price according to done work if needed
                m_days, m_amount = mission.done_work_k()
                if not mission.price:
                    mission.price = 0  # default to 0 if not defined in elastic mode
                if m_amount > mission.price:
                    mission.price = m_amount
                    mission.save()
                    price_updated_missions.append(mission)

    response = render(request, "staffing/consultant_timesheet.html",
                      {"consultant": consultant,
                       "form": form,
                       "read_only": readOnly,
                       "days": days,
                       "month": month,
                       "timesheet_view": timesheet_view,
                       "missions": missions,
                       "working_days_balance": wDaysBalance,
                       "working_days": wDays,
                       "warning": warning,
                       "management_mode_error": validation_error,
                       "price_updated_missions": price_updated_missions,
                       "staffings_updated": staffings_updated,
                       "next_date": next_date,
                       "previous_date": previous_date,
                       "previous_date_enabled": previous_date_enabled,
                       "previous_week": previous_week,
                       "next_week": next_week,
                       "today": today,
                       "is_current_month": month == date.today().replace(day=1),
                       "holidays_info": holidays_info,
                       "user": request.user})

    # store user view type preference in a cookie
    if timesheet_view_user_preference:
        response.set_cookie('timesheetViewUserPreference', timesheet_view)

    return response


def consultant_csv_timesheet(request, consultant, days, month, missions):
    """@return: csv timesheet for a given consultant"""
    # This "view" is never called directly but only through consultant_timesheet view
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = "attachment; filename=%s" % _("timesheet.csv")
    response.write(codecs.BOM_UTF8)  # Poor excel needs tiger bom to understand UTF-8 easily

    writer = csv.writer(response, delimiter=';')

    # Header
    writer.writerow(["%s - %s" % (consultant, month), ])

    # Days
    writer.writerow(["", ""] + [d.day for d in days])
    writer.writerow([_("Mission"), _("Deal id")]
                     + [_(d.strftime("%a")) for d in days] + [_("total")])

    timestring_formatter = TIMESTRING_FORMATTER[settings.TIMESHEET_INPUT_METHOD]

    for mission in missions:
        total = 0
        row = [mission, mission.mission_id()]
        timesheets = Timesheet.objects.select_related().filter(consultant=consultant).filter(mission=mission)
        for day in days:
            try:
                timesheet = timesheets.get(working_date=day)
                row.append(timestring_formatter(timesheet.charge))
                total += timesheet.charge
            except Timesheet.DoesNotExist:
                row.append("")
        row.append(formats.number_format(total))
        writer.writerow(row)

    return response


@pydici_non_public
def mission_timesheet(request, mission_id):
    """Mission timesheet"""
    mission = Mission.objects.get(id=mission_id)
    current_month = date.today().replace(day=1)  # Current month
    consultants = mission.consultants()
    consultant_rates = mission.consultant_rates()

    if "csv" in request.GET:
        return mission_csv_timesheet(request, mission, consultants, end=date.today())
    if "pdf" in request.GET:
        return MissionTimesheetReportPdf.as_view()(request, mission=mission, end=date.today())
    if "csv_grouped" in request.GET:
        return mission_csv_timesheet_grouped(request, mission, consultants, end=date.today())

    if not request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest':
        # This view should only be accessed by ajax request. Redirect lost users
        return redirect("staffing:mission_home", mission_id)

    # Gather timesheet (Only consider timesheet up to today)
    timesheets = Timesheet.objects.filter(mission=mission).filter(working_date__lt=date.today()).order_by("working_date")
    timesheetMonths = list(timesheets.dates("working_date", "month"))

    # Gather forecaster (till current month)
    staffings = Staffing.objects.filter(mission=mission).filter(staffing_date__gte=current_month).order_by("staffing_date")
    staffingMonths = list(staffings.dates("staffing_date", "month"))

    missionData = []  # list of tuple (consultant, (charge month 1, charge month 2), (forecast month 1, forcast month2), estimated)
    for consultant in consultants:
        # Timesheet data
        timesheetData = []
        data = dict(timesheets.filter(consultant=consultant).annotate(month=TruncMonth("working_date")).values_list("month").annotate(Sum("charge")).order_by("month"))

        for month in timesheetMonths:
            n_days = data.get(month, 0)
            timesheetData.append(n_days)

        timesheetData.append(sum(timesheetData))  # Add total per consultant
        timesheetData.append(timesheetData[-1] * consultant_rates[consultant][0] / 1000)  # Add total in money

        # Forecast staffing data
        staffingData = []
        for month in staffingMonths:
            data = sum([t.charge for t in staffings.filter(consultant=consultant) if (t.staffing_date.month == month.month and t.staffing_date.year == month.year)])
            if timesheetMonths and \
               date(timesheetMonths[-1].year, timesheetMonths[-1].month, 1) == current_month and \
               date(month.year, month.month, 1) == current_month:
                # Remove timesheet days from current month forecast days
                data -= timesheetData[-3]  # Last is total in money, the one before is total in days
                if data < 0:
                    data = 0  # If timesheet is superior to forecasted, don't consider negative forecasting staffing
            staffingData.append(data)
        staffingData.append(sum(staffingData))  # Add total per consultant
        staffingData.append(staffingData[-1] * consultant_rates[consultant][0] / 1000)  # Add total in money

        # Estimated (= timesheet + forecast staffing)
        estimatedData = (timesheetData[-2] + staffingData[-2], timesheetData[-1] + staffingData[-1])
        # Add tuple to data
        missionData.append((consultant, timesheetData, staffingData, estimatedData))

    # Compute the total daily rate for each month of the mission
    timesheetTotalAmount = []
    staffingTotalAmount = []
    for consultant, timesheet, staffing, estimated in missionData:
        rate = consultant_rates[consultant][0]
        # We don't compute the average rate for total (k€) columns, hence the [:-1]
        valuedTimesheet = [days * rate / 1000 for days in  timesheet[:-1]]
        valuedStaffing = [days * rate / 1000 for days in staffing[:-1]]
        timesheetTotalAmount = [sum(x) for x in zip_longest(timesheetTotalAmount, valuedTimesheet, fillvalue=0)]
        staffingTotalAmount = [sum(x) for x in zip_longest(staffingTotalAmount, valuedStaffing, fillvalue=0)]

    # Compute total per month
    timesheetTotal = [timesheet for consultant, timesheet, staffing, estimated in missionData]
    timesheetTotal = zip(*timesheetTotal)  # [ [1, 2, 3], [4, 5, 6]... ] => [ [1, 4], [2, 5], [4, 6]...]
    timesheetTotal = [sum(t) for t in timesheetTotal]
    staffingTotal = [staffing for consultant, timesheet, staffing, estimated in missionData]
    staffingTotal = zip(*staffingTotal)  # [ [1, 2, 3], [4, 5, 6]... ] => [ [1, 4], [2, 5], [4, 6]...]
    staffingTotal = [sum(t) for t in staffingTotal]

    # average = total 1000 * rate / number of billed days
    timesheetAverageRate = list(map(lambda t, d: (1000 * t / d) if d else 0, timesheetTotalAmount, timesheetTotal[:-1]))
    staffingAverageRate = list(map(lambda t, d: (1000 * t / d) if d else 0, staffingTotalAmount, staffingTotal[:-1]))

    # Total estimated (timesheet + staffing)
    if timesheetTotal and staffingTotal:
        estimatedTotal = (timesheetTotal[-2] + staffingTotal[-2], timesheetTotal[-1] + staffingTotal[-1])
    else:
        estimatedTotal = (0, 0)

    # compute margin indicators
    objectiveMargin = mission.objectiveMargin()
    if mission.price and timesheetTotal and staffingTotal:
        currentUnused = to_int_or_round(float(mission.price) - timesheetTotal[-1], 3)
        forecastedUnused = to_int_or_round(float(mission.price) - timesheetTotal[-1] - staffingTotal[-1], 3)
    else:
        currentUnused = 0
        forecastedUnused = 0

    if mission.price and timesheetTotal and staffingTotal and mission.billing_mode == "FIXED_PRICE":
        margin = to_int_or_round(forecastedUnused + sum(objectiveMargin.values())/1000, 3)
        daysTotal = timesheetTotal[-2] + staffingTotal[-2]
        avgDailyRate = int((1000.0 * float(mission.price) / daysTotal)) if daysTotal > 0 else 0
    else:
        margin = 0
        avgDailyRate = 0

    # pad to 8 values
    padded_mission_data = []
    for consultant, timesheet, staffing, estimated in missionData:
        padded_mission_data.append((consultant, timesheet, staffing, estimated, None, None, None, None))
    missionData = padded_mission_data

    # add total
    missionData.append((None, timesheetTotal, staffingTotal, estimatedTotal,
                        timesheetTotalAmount[:-1], staffingTotalAmount[:-1],  # We remove last one not to  display total twice
                        timesheetAverageRate, staffingAverageRate))

    missionData = list(map(to_int_or_round, missionData))

    # Prepare data for graph
    isoTimesheetDates = [t.isoformat() for t in timesheetMonths]
    if len(timesheetMonths) > 0:
        minDate = previousMonth(timesheetMonths[0]).isoformat()
    else:
        minDate = previousMonth(date.today()).isoformat()
    isoStaffingDates = [t.isoformat() for t in staffingMonths]
    if len(isoStaffingDates) > 0 and len(isoTimesheetDates) > 0:
        if isoTimesheetDates[-1] == isoStaffingDates[0]:
            # We have an overlap
            isoDates = isoTimesheetDates + isoStaffingDates[1:]
            graph_timesheet = timesheetTotalAmount[:-1] + [0,]*len(isoStaffingDates[1:])
            graph_staffing = [0,]*len(isoTimesheetDates[:-1]) + staffingTotalAmount[:-1]
        else:
            # Both timesheet and staffing but no overlap
            isoDates = isoTimesheetDates + isoStaffingDates
            graph_timesheet = timesheetTotalAmount[:-1] + [0,]*len(isoStaffingDates)
            graph_staffing = [0,]*len(isoTimesheetDates) + staffingTotalAmount[:-1]
    else:
        # Only timesheet or staffing
        isoDates = isoTimesheetDates + isoStaffingDates
        graph_timesheet = timesheetTotalAmount[:-1]
        graph_staffing = [0,]*len(isoTimesheetDates) + staffingTotalAmount[:-1]

    graph_data = [["dataTimesheet"] + to_int_or_round(cumulateList(graph_timesheet)),
                  ["dataStaffing"] + to_int_or_round(cumulateList(graph_staffing)),
                  ["dates"] + isoDates]

    return render(request, "staffing/mission_timesheet.html",
                  {"mission": mission,
                   "margin": margin,
                   "objective_margin": objectiveMargin,
                   "objective_margin_total": sum(objectiveMargin.values()),
                   "forecasted_unused": forecastedUnused,
                   "current_unused": currentUnused,
                   "timesheet_months": timesheetMonths,
                   "staffing_months": staffingMonths,
                   "mission_data": missionData,
                   "consultant_rates": consultant_rates,
                   "avg_daily_rate": avgDailyRate,
                   "graph_data": json.dumps(graph_data),
                   "graph_data_timesheet": json.dumps(graph_data),
                   "series_colors": COLORS,
                   "min_date" : minDate,
                   "user": request.user})


@pydici_non_public
@pydici_feature("reports")
def mission_csv_timesheet(request, mission, consultants, start=None, end=None):
    """@return: csv timesheet for a given mission"""
    # This "view" is never called directly but only through consultant_timesheet view
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = "attachment; filename=%s.csv" % mission.mission_id()
    response.write(codecs.BOM_UTF8)  # Poor excel needs tiger bom to understand UTF-8 easily

    writer = csv.writer(response, delimiter=';')
    for line in timesheet_report_data(mission, padding=True, start=start, end=end):
        writer.writerow(line)

    return response


@pydici_non_public
@pydici_feature("reports")
def mission_csv_timesheet_grouped(request, mission, consultants, start=None, end=None):
    """@return: csv timesheet for a given mission, grouped by daily rate"""
    # This "view" is never called directly but only through consultant_timesheet view
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = "attachment; filename=%s.csv" % mission.mission_id()
    response.write(codecs.BOM_UTF8)  # Poor excel needs tiger bom to understand UTF-8 easily

    writer = csv.writer(response, delimiter=';')
    for line in timesheet_report_data_grouped(mission, start=start, end=end):
        writer.writerow(line)

    return response


class MissionTimesheetReportPdf(PydiciNonPublicdMixin, WeasyTemplateView):
    template_name = 'staffing/mission_timesheet_report.html'

    def get_context_data(self, **kwargs):
        context = super(MissionTimesheetReportPdf, self).get_context_data(**kwargs)
        self.mission = self.kwargs["mission"]
        context["mission"] = self.mission
        context["timesheet_data"] = timesheet_report_data(self.mission, padding=True,
                                                          start=self.kwargs.get("start"),
                                                          end=self.kwargs.get("end"))
        return context

    @method_decorator(pydici_feature("reports"))
    def dispatch(self, *args, **kwargs):
        return super(MissionTimesheetReportPdf, self).dispatch(*args, **kwargs)


@pydici_non_public
@pydici_feature("reports")
def all_timesheet(request, year=None, month=None):

    # var for filtering
    subsidiary = get_subsidiary_from_session(request)
    timesheets = None

    pf = PersistentFilters(request)
    consultant_filter = ConsultantFilter(pf.filter_data(ConsultantFilter), request=request)

    if year and month:
        month = date(int(year), int(month), 1)
    else:
        month = date.today().replace(day=1)  # We use the first day to represent month

    previous_date = (month - timedelta(days=5)).replace(day=1)
    next_date = nextMonth(month)
    timesheets = Timesheet.objects.filter(working_date__gte=month)
    timesheets = timesheets.filter(working_date__lt=next_date.replace(day=1))  # Discard next month
    timesheets = timesheets.filter(consultant__in=consultant_filter.qs)

    if subsidiary:
        timesheets = timesheets.filter(consultant__company=subsidiary)

    timesheets = timesheets.values("consultant", "mission")  # group by consultant, mission
    timesheets = timesheets.annotate(sum=Sum('charge')).order_by("mission", "consultant")  # Sum and clean order by (else, group by won't work because of default ordering)
    consultants = list(set([i["consultant"] for i in timesheets]))
    missions = list(set([i["mission"] for i in timesheets]))
    consultants = Consultant.objects.filter(id__in=consultants).order_by("name")
    missions = sortMissions(Mission.objects.filter(id__in=missions))
    charges = {}

    if "csv" in request.GET:
        # Simple consultant list
        data = list(consultants)
    else:
        data = [mark_safe("<a href='%s?year=%s&month=%s#tab-timesheet' class='pydici-tooltip' title='%s'>%s</a>" % (reverse("people:consultant_home", args=[consultant.trigramme]),
                                                                                   month.year,
                                                                                   month.month,
                                                                                   escape(consultant.name),
                                                                                   escape(consultant.trigramme))) for consultant in consultants]
    data = [[_("Mission")] + data]
    for timesheet in timesheets:
        charges[(timesheet["mission"], timesheet["consultant"])] = to_int_or_round(timesheet["sum"], 2)
    for mission in missions:
        mission_data = escape(str(mission))
        missionUrl = "<a href='%s' class='pydici-tooltip' title='%s'>%s</a>" % (reverse("staffing:mission_home", args=[mission.id, ]),
                                        escape(mission.mission_id()),
                                        (mission_data[:75] + '...' if len(mission_data) > 75 else mission_data))

        if "csv" in request.GET:
            # Simple mission name
            consultantData = [mission.full_name()]
        else:
            # Drill down link
            consultantData = [mark_safe(missionUrl)]
        for consultant in consultants:
            consultantData.append(charges.get((mission.id, consultant.id), 0))
        data.append(consultantData)
    charges = data

    # Compute total per consultant
    if len(charges) > 1:
        total = [i[1:] for i in charges[1:]]
        total = zip(*total)  # [ [1, 2, 3], [4, 5, 6]... ] => [ [1, 4], [2, 5], [4, 6]...]
        total = [sum(t) for t in total]
        charges.append([_("Total")] + total)
    else:
        # Set charges to None to allow proper message on template
        charges = None

    # Add days without lunch ticket
    ticketData = []
    for consultant in consultants:
        lunchTickets = LunchTicket.objects.filter(consultant=consultant)
        lunchTickets = lunchTickets.filter(lunch_date__gte=month).filter(lunch_date__lt=next_date)
        ticketData.append(lunchTickets.count())

    if charges:
        charges.append([_("Days without lunch ticket")] + ticketData)

    #          , Cons1, Cons2, Cons3
    # Mission 1, M1/C1, M1/C2, M1/C3
    # Mission 2, M2/C1, M2/C2, M2/C3
    # with. tk   C1,    C2,    C3...

    if "csv" in request.GET and charges:
        # Return CSV timesheet
        return all_csv_timesheet(request, charges, month)
    else:
        # Return html page
        return render(request, "staffing/all_timesheet.html",
                      {"user": request.user,
                       "next_date": next_date,
                       "previous_date": previous_date,
                       "month": month,
                       "consultants": consultants,
                       "consultant_filter": consultant_filter,
                       "consultant_filter_form_helper": ConsultantFilterFormHelper(),
                       "missions": missions,
                       "charges": charges})

@pydici_non_public
@pydici_feature("reports")
def all_csv_timesheet(request, charges, month):
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = "attachment; filename=%s" % _("timesheet.csv")
    response.write(codecs.BOM_UTF8)  # Poor excel needs tiger bom to understand UTF-8 easily

    writer = csv.writer(response, delimiter=';')

    # Header
    writer.writerow([month])
    for charge in charges:
        row = []
        for i in charge:
            if isinstance(i, float):
                i = formats.number_format(i)
            row.append(i)
        writer.writerow(row)
    return response


@pydici_non_public
@pydici_feature("reports")
def detailed_csv_timesheet(request, year=None, month=None):
    """Detailed timesheet with mission, consultant, and rates
    Intended for accounting third party system or spreadsheet analysis"""
    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = "attachment; filename=%s" % _("timesheet.csv")
    response.write(codecs.BOM_UTF8)  # Poor excel needs tiger bom to understand UTF-8 easily

    writer = csv.writer(response, delimiter=';')

    if year and month:
        month = date(int(year), int(month), 1)
    else:
        month = date.today().replace(day=1)  # We use the first day to represent month

    next_month = nextMonth(month)

    # Header
    header = [_("Lead"), _("Deal id"), _("Lead Price (k€)"), _("Mission"), _("Mission id"), _("Billing mode"), _("Mission Price (k€)"),
              _("Consultant"), _("Daily rate"), _("Bought daily rate"), _("Past done days"), _("Done days"), _("Days to be done")]
    writer.writerow([month,])
    writer.writerow(header)

    missions = Mission.objects.filter(Q(timesheet__working_date__gte=month, timesheet__working_date__lt=next_month) |
                                      Q(staffing__staffing_date__gte=month, staffing__staffing_date__lt=next_month))
    missions = missions.distinct().order_by("lead")

    for mission in missions:
        for consultant in mission.consultants():
            row = [mission.lead if mission.lead else "", mission.lead.deal_id if mission.lead else "",
                   mission.lead.sales if mission.lead else 0, mission,
                   mission.mission_id(), mission.get_billing_mode_display(),
                   formats.number_format(mission.price) if mission.price else 0, consultant]
            # Rates
            try:
                financialCondition = FinancialCondition.objects.get(consultant=consultant, mission=mission)
                row.append(formats.number_format(financialCondition.daily_rate) if financialCondition.daily_rate else 0)
                row.append(formats.number_format(financialCondition.bought_daily_rate) if financialCondition.bought_daily_rate else 0)
            except FinancialCondition.DoesNotExist:
                row.extend([0, 0])
            # Past timesheet
            timesheet = Timesheet.objects.filter(mission=mission, consultant=consultant,
                                                 working_date__lt=month).aggregate(Sum("charge"))["charge__sum"]
            row.append(formats.number_format(timesheet) if timesheet else 0)
            # Current month timesheet
            timesheet = Timesheet.objects.filter(mission=mission, consultant=consultant,
                                                 working_date__gte=month,
                                                 working_date__lt=next_month).aggregate(Sum("charge"))["charge__sum"]
            row.append(formats.number_format(timesheet) if timesheet else 0)
            # Forecasted staffing
            forecast = Staffing.objects.filter(mission=mission, consultant=consultant,
                                               staffing_date__gte=next_month).aggregate(Sum("charge"))["charge__sum"]
            row.append(formats.number_format(forecast) if forecast else 0)

            writer.writerow(row)

    return response

@pydici_non_public
@pydici_feature("management")
def holiday_csv_timesheet(request, year=None, month=None):
    """Export holidays timesheet in a convenient format for pay application"""
    if year and month:
        month = date(int(year), int(month), 1)
    else:
        month = previousMonth(date.today().replace(day=1))
    holidays_days = PublicHoliday.objects.all().values_list("day", flat=True)
    subsidiary = get_subsidiary_from_session(request)

    response = HttpResponse(content_type="text/csv")
    response["Content-Disposition"] = "attachment; filename=%s" % _("holidays_timesheet.csv")
    response.write(codecs.BOM_UTF8)  # Poor excel needs tiger bom to understand UTF-8 easily

    writer = csv.writer(response, delimiter=';')

    consultants = Consultant.objects.filter(subcontractor=False)

    if subsidiary:
        consultants = consultants.filter(company=subsidiary)

    # gather missions holidays types
    holidays_types = Mission.objects.filter(nature="HOLIDAYS", timesheet__working_date__gte=month, timesheet__working_date__lt=nextMonth(month))
    holidays_types = holidays_types.filter(timesheet__consultant__in=consultants).distinct()

    holidays = {}  # Holidays segments. Key is consultant, value is dict with holiday type as key and value the list of timesheet
    for consultant in consultants:
        timesheets = Timesheet.objects.filter(consultant=consultant)
        timesheets = timesheets.filter(working_date__gte=month,  working_date__lt=nextMonth(month))
        # no timesheet at all ? forget about this one
        if timesheets.count() == 0:
            continue
        timesheets = timesheets.filter(mission__nature = "HOLIDAYS")
        timesheets = timesheets.order_by("working_date", "mission_id")
        holidays[consultant] = {m: [] for m in holidays_types}
        current_holiday = [] # current holiday segment, as a list of Timesheet objects
        for timesheet in timesheets:
            if current_holiday:
                # Is it a continuation or a new segment ?
                change_type = current_holiday[-1].mission != timesheet.mission
                day_break = (timesheet.working_date.day - current_holiday[-1].working_date.day) > 1
                partial_day = timesheet.charge < 1 or current_holiday[-1].charge < 1
                if day_break:  # Real break or just a continuation over weekend or public holiday day ?
                    yesterday = timesheet.working_date
                    while True:
                        yesterday -= timedelta(1)
                        if yesterday.weekday() in (5, 6) or yesterday in holidays_days:
                            continue
                        if yesterday == current_holiday[-1].working_date:
                            day_break = False  # It was really a continuation over weekend or public holiday day
                        break
                if change_type or day_break or partial_day:
                    # new holiday segment
                    holidays[consultant][current_holiday[0].mission].append(current_holiday)
                    current_holiday = [timesheet]
                else:
                    # continuation
                    current_holiday.append(timesheet)
            else:
                # Start a new holiday segment
                current_holiday = [timesheet]
        # End of looping of consultant timesheet. Handle last holidays segment
        if current_holiday:
            holidays[consultant][current_holiday[0].mission].append(current_holiday)

    title = [_("trigramme"), _("name"), _("profil"), _("company"), _("type"), _("start"), _("end"), _("total")]
    writer.writerow(title)
    for consultant, consultant_holidays in holidays.items():
        for holiday_mission, segments in holidays[consultant].items():
            base_row = [consultant.trigramme, consultant.name, str(consultant.profil), consultant.company, holiday_mission]
            for segment in holidays[consultant][holiday_mission]:
                row = base_row.copy()
                row.append(segment[0].working_date)
                row.append(segment[-1].working_date)
                row.append(sum([t.charge for t in segment]))
                writer.writerow(row)

    return response

@pydici_non_public
@pydici_feature("holiday_manager")
def upload_holiday_balance(request):
    """Upload holiday balance from a CSV file"""
    if request.method == "POST":
        form = HolidayBalanceForm(request.POST, request.FILES)
        if form.is_valid():
            csv_file = request.FILES["file"]
            csv_file.seek(0)
            io = StringIO(csv_file.read().decode('utf-8'))
            dialect = csv.Sniffer().sniff(io.read(1024), delimiters=";,") # guess separator
            io.seek(0)
            for i in range(form.cleaned_data["skip_lines"]):
                io.readline()  # skip header lines
            lines = 1
            errors = 0
            for row in csv.reader(io, dialect=dialect):
                try:
                    consultant = Consultant.objects.get(trigramme=row[form.cleaned_data["consultant_column"] - 1])
                    balance = locale.atof(row[form.cleaned_data["balance_column"] - 1].replace(',', '.'))  # Weak code...
                    # remove any previous balance for this consultant and balance type
                    HolidayBalance.objects.filter(
                        consultant=consultant,
                        balance_type=form.cleaned_data["balance_type"],
                    ).delete()
                    # create new balance
                    HolidayBalance.objects.create(
                        consultant=consultant,
                        balance_type=form.cleaned_data["balance_type"],
                        balance=balance,
                        balance_date=form.cleaned_data["balance_date"],
                    )
                except Consultant.DoesNotExist:
                    messages.error(request, f"Consultant {row[form.cleaned_data['consultant_column'] - 1]} not found (line {lines}): {row}")
                    errors += 1
                except Exception as e:
                    messages.error(request, f"Error while processing row {row}: {e} line {lines}")
                    errors += 1
                lines += 1
            messages.info(request, f"Successfully processed {lines} lines")
            if errors > 0:
                messages.error(request, f"Encountered {errors} errors")
            return redirect("staffing:upload_holiday_balance")
    else:
        form = HolidayBalanceForm()

    return render(request, "staffing/upload_holiday_balance.html", {"form": form})


@pydici_non_public
@pydici_feature("management")
def holiday_balances_report(request):
    """Display holiday balances for current month"""
    balances = HolidayBalance.objects.filter(consultant__active=True)
    subsidiary = get_subsidiary_from_session(request)
    if subsidiary:
        balances = balances.filter(consultant__company=subsidiary)

    pf = PersistentFilters(request)
    filter = ConsultantFilter(pf.filter_data(ConsultantFilter), queryset=Consultant.objects.filter(active=True), request=request)
    balances = balances.filter(consultant__in= filter.qs.filter(active=True))

    data = []
    for balance in balances:
        data.append({
            _("consultant"): str(balance.consultant),
            _("subsidiary"): str(balance.consultant.company),
            _("balance") : balance.balance,
            _("balance date"): balance.balance_date.strftime("%Y-%m"),
            _("type"): balance.balance_type.name,
            _("origin"): _("external system")
        })
        data.append({
            _("consultant"): str(balance.consultant),
            _("subsidiary"): str(balance.consultant.company),
            _("balance") : max(0, balance.forecast_balance(date.today().replace(day=1))),
            _("balance date"): date.today().strftime("%Y-%m"),
            _("type"): balance.balance_type.name,
            _("origin"): _("computed")
        })
        data.append({
            _("consultant"): str(balance.consultant),
            _("subsidiary"): str(balance.consultant.company),
            _("balance") : max(0, balance.forecast_balance(date.today().replace(day=1), exclude_current_month=True)),
            _("balance date"): date.today().strftime("%Y-%m"),
            _("type"): balance.balance_type.name,
            _("origin"): _("computed without taken days")
        })
        forecasted_holidays = Timesheet.objects.filter(consultant=balance.consultant, working_date__gt=nextMonth(date.today()),
            mission__in=balance.balance_type.missions.all()).aggregate(Sum('charge'))['charge__sum'] or 0
        if balance.balance_type.upstream_balance_type:
            forecasted_holidays = 0 # Don't count twice.
        data.append({
            _("consultant"): str(balance.consultant),
            _("subsidiary"): str(balance.consultant.company),
            _("balance") : forecasted_holidays,
            _("balance date"): _("Starting next month"),
            _("type"): balance.balance_type.name,
            _("origin"): _("computed from planned holidays")
        })

    return render(request, "staffing/holiday_balances_report.html",
        {"data": json.dumps(data), "filter": filter, "filter_form_helper": ConsultantFilterFormHelper(), "user": request.user})


@pydici_non_public
@pydici_feature("management")
def holidays_planning(request, year=None, month=None):
    """Display forecasted holidays of all consultants"""
    # We use the first day to represent month
    if year and month:
        month = date(int(year), int(month), 1)
    else:
        month = date.today().replace(day=1)

    pf = PersistentFilters(request)
    filter = ConsultantFilter(pf.filter_data(ConsultantFilter), queryset=Consultant.objects.filter(active=True), request=request)

    holidays_days = PublicHoliday.objects.all().values_list("day", flat=True)
    days = daysOfMonth(month)
    data = []

    if date.today().replace(day=1) == month:
        today = datetime.today().day
    else:
        today = 0

    next_month = nextMonth(month)
    previous_month = previousMonth(month)
    consultants = filter.qs.filter(active=True)

    for consultant in consultants:
        consultantData = [consultant, ]
        consultantHolidays = Timesheet.objects.filter(working_date__gte=month, working_date__lt=next_month,
                                                      consultant=consultant, mission__nature="HOLIDAYS", charge__gt=0).values_list("working_date", flat=True)
        for day in days:
            if day.isoweekday() in (6, 7) or day in holidays_days:
                consultantData.append("no-holidays")
            elif day in consultantHolidays:
                consultantData.append("in-holidays")
            else:
                consultantData.append("holidays-weekend")
        data.append(consultantData)

    return render(request, "staffing/holidays_planning.html",
                  {"days": days,
                   "data": data,
                   "month": month,
                   "today": today,
                   "previous_month": previous_month,
                   "next_month": next_month,
                   "filter": filter,
                   "filter_form_helper": ConsultantFilterFormHelper(),
                   "user": request.user, })


@pydici_non_public
@pydici_feature("reports")
def rate_objective_report(request):
    data = []
    consultants = Consultant.objects.filter(productive=True).filter(active=True).filter(subcontractor=False)
    subsidiary = get_subsidiary_from_session(request)
    if subsidiary:
        consultants = consultants.filter(company=subsidiary)
    working_date_current = date.today()
    working_date_next_year = date.today() + timedelta(365)
    for consultant in consultants:
        for horizon, working_date in ((_("current"), working_date_current), (_("next"), working_date_next_year)):
            for rate_type, rate_label in RateObjective.RATE_TYPE:
                rate_objective = consultant.get_rate_objective(working_date=working_date, rate_type=rate_type)
                data.append({
                    _("consultant"): consultant.name,
                    _("subsidiary"): str(consultant.company),
                    _("type"): str(rate_label),
                    _("horizon"): horizon,
                    _("amount"): rate_objective.rate if rate_objective else None
                })
    return render(request, "staffing/rate_objective_report.html", {"data": json.dumps(data),
                                                                 "derivedAttributes": [],})


@pydici_non_public
@pydici_feature("reports")
@cache_page(60*10*10)
def rates_report(request):
    data = []
    periods = []
    step = request.GET.get("step", "year")
    if step == "month":
        month = date.today().replace(day=1)
        for i in range(1, 13):
            periods.append(((month - timedelta(30*i)).replace(day=1), (month - timedelta(30*(i-1))).replace(day=1)))
    else:
        fiscal_year_month = int(get_parameter("FISCAL_YEAR_MONTH"))
        current_year = date.today().year
        for year in [current_year - i for i in range(6)]:
            periods.append([date(year, fiscal_year_month, 1), date(year + 1, fiscal_year_month, 1)])
    consultants = Consultant.objects.filter(productive=True, subcontractor=False)
    subsidiary = get_subsidiary_from_session(request)
    if subsidiary:
        consultants = consultants.filter(company=subsidiary)

    consultants = consultants.filter(timesheet__working_date__gte=periods[-1][0]).distinct()

    for start_date, end_date in periods:
        for consultant in consultants:
            amount = 100 * consultant.get_production_rate(start_date=start_date, end_date=end_date)
            if amount:
                data.append({
                    _("consultant"): consultant.name,
                    _("profile"): str(consultant.profil),
                    _("subsidiary"): str(consultant.company),
                    _("type"): _("production rate"),
                    _("period"): start_date.isoformat(),
                    _("amount"): amount
            })
            prod_days = Timesheet.objects.filter(consultant=consultant,
                                                 charge__gt=0,
                                                 working_date__gte=start_date,
                                                 working_date__lt=end_date,
                                                 mission__nature="PROD").aggregate(Sum("charge"))["charge__sum"]
            turnover = consultant.get_turnover(start_date=start_date, end_date=end_date)
            if turnover > 0 and prod_days:
                data.append({
                    _("consultant"): consultant.name,
                    _("profile"): str(consultant.profil),
                    _("subsidiary"): str(consultant.company),
                    _("type"): _("daily rate"),
                    _("period"): start_date.isoformat(),
                    _("amount"): turnover / prod_days
            })
    return render(request, "staffing/rates_report.html", {"data": json.dumps(data),
                                                          "derivedAttributes": [],
                                                          "step": step})

@pydici_non_public
@pydici_feature("reports")
def missions_report(request, start_year=None, end_year=None, nature="HOLIDAYS"):
    """Reports about holidays or non-prod missions"""
    data = []
    month = int(get_parameter("FISCAL_YEAR_MONTH"))

    if nature == "WORKING":
        nature_filter = ["PROD", "NONPROD"]
        mission_type = "mission__nature"
    else:
        nature_filter = [nature]
        mission_type = "mission__description"

    timesheets = Timesheet.objects.filter(mission__nature__in=nature_filter, working_date__lte=date.today())
    subsidiary = get_subsidiary_from_session(request)
    if subsidiary:
        timesheets = timesheets.filter(consultant__company=subsidiary)


    years = get_fiscal_years_from_qs(timesheets, "working_date")

    if not years:
        return HttpResponse()

    if start_year is None:
        if years:
            year = years[-1]
        else:
            year = date.today().year
    else:
        year = int(start_year[0:4])

    if end_year is None:
        span = 1
    else:
        span = int(end_year[0:4]) - year
        span = min(span, 5)
        span = max(span, 1)

    start = date(year, month, 1)
    end = date(year + span, month, 1)
    timesheets = timesheets.filter(working_date__gte=start, working_date__lt=end)

    timesheets =timesheets.annotate(month=TruncMonth("working_date"))
    timesheets = timesheets.values("month", "mission__description", "consultant__name", "mission__nature", "consultant__profil__name", "consultant__company__name").annotate(Sum("charge")).order_by("month")

    for timesheet in timesheets:
        # Thank you sqlite for those sad lines of code
        month = timesheet["month"]
        if month and isinstance(month, (datetime, date)):
            month = month.strftime("%Y-%m")
        data.append({
            _("month") : month,
            _("type"): timesheet.get(mission_type),
            _("consultant"): timesheet["consultant__name"],
            _("subsidiary"): timesheet["consultant__company__name"],
            _("profil"): timesheet["consultant__profil__name"],
            _("days"): timesheet["charge__sum"],
        })

    return render(request, "staffing/missions_report.html", {"data": json.dumps(data),
                                                             "start_date": start,
                                                             "end_date": end,
                                                             "nature": nature,
                                                             "derivedAttributes": [],})


@pydici_non_public
@pydici_feature("leads")
@permission_required("staffing.add_mission")
def create_new_mission_from_lead(request, lead_id):
    """Create a new mission on the given lead. Mission are created with same nature
    and probability than the fist mission.
    Used when a lead has more than one mission as only the default (first) mission
    is created during standard lead workflow.
    An error message will be returned if the given lead does not already have a mission"""
    try:
        lead = Lead.objects.get(id=lead_id)
    except Lead.DoesNotExist:
        raise Http404

    if lead.mission_set.count() == 0:
        # No mission defined, return an error
        return HttpResponse(_("This lead has no mission defined"))

    # We use first mission as model to create to new one
    modelMission = lead.mission_set.all()[0]

    # Create new mission on this lead
    mission = Mission()
    mission.lead = lead
    mission.responsible = lead.responsible
    mission.nature = modelMission.nature
    mission.probability = modelMission.probability
    mission.probability_auto = True
    mission.subsidiary = lead.subsidiary
    mission.save()
    mission.create_default_staffing()  # Initialize default staffing

    # Redirect user to change page of the mission
    # in order to type description and deal id
    return HttpResponseRedirect(reverse("staffing:mission_update", args=[mission.id, ]) + "?return_to=" + lead.get_absolute_url() + "#goto_tab-missions")


@pydici_non_public
def mission_consultant_rate(request, mission_id, consultant_id):
    """Select or create financial condition for this consultant/mission tuple and update it with htmx"""
    if not (request.user.has_perm("staffing.add_financialcondition") and
            request.user.has_perm("staffing.change_financialcondition")):
        return HttpResponseForbidden()

    try:
        mission = Mission.objects.get(id=mission_id)
        consultant = Consultant.objects.get(id=consultant_id)
        condition, created = FinancialCondition.objects.get_or_create(mission=mission, consultant=consultant,
                                                                      defaults={"daily_rate": 0})
    except (Mission.DoesNotExist, Consultant.DoesNotExist):
        return HttpResponse(_("Mission or consultant does not exist"), status=404)

    if request.method == "GET":
        edit = True
    else:
        edit = False
        change = None
        if request.POST.get("sold"):
            value = request.POST["sold"]
            change = {_(f"daily rate for {consultant}"): [condition.daily_rate, value]}
            condition.daily_rate = value

        if request.POST.get("bought"):
            value = request.POST["bought"]
            change = {_(f"bought daily rate for {consultant}"): [condition.daily_rate, value]}
            condition.bought_daily_rate = value

        if change:
            try:
                condition.save()
                cache.delete("Mission.consultant_rates%s" % mission.id)  # flush rate cache
            except ValueError:
                return HttpResponse(status=400)
            if mission.responsible:
                compute_consultant_tasks.delay(mission.responsible.id)
            LogEntry.objects.log_create(instance=mission, actor=request.user, action=LogEntry.Action.UPDATE, changes=change)

    objective_dates, rates = compute_mission_consultant_rates(mission)
    return render(request, "staffing/_mission_consultants_rate.html", {"mission": mission, "consultant": consultant,
                                                                       "rate": rates[consultant], "edit": edit})


@pydici_non_public
@pydici_feature("staffing")
def mission_update(request):
    """Update mission attribute (probability, billing_mode and management mode).
    This is intended to be used through a jquery jeditable call"""
    if request.method == "GET":
        # Return authorized values
        attribute, mission_id = request.GET["id"].split("-")
        mission = Mission.objects.get(id=mission_id)  # If no mission found, it fails, that's what we want
        if attribute == "billing_mode":
            values = dict(Mission.BILLING_MODES)
            if mission.billing_mode:
                values = {mission.billing_mode: values.pop(mission.billing_mode), **values}
            if mission.management_mode == "ELASTIC":
                del values["FIXED_PRICE"]
        elif attribute == "management_mode":
            values = dict(Mission.MANAGEMENT_MODES)
            values = { mission.management_mode: values.pop(mission.management_mode), **values}
            if mission.billing_mode == "FIXED_PRICE":
                del values["ELASTIC"]
        elif attribute == "probability":
            values = dict(Mission.PROBABILITY)
        else:
            values = {}
        return HttpResponse(json.dumps(values))
    elif request.method == "POST":
        # Update mission attributes
        attribute, mission_id = request.POST["id"].split("-")
        value = request.POST["value"]
        mission = Mission.objects.get(id=mission_id)  # If no mission found, it fails, that's what we want
        billingModes = dict(Mission.BILLING_MODES)
        managementModes = dict(Mission.MANAGEMENT_MODES)
        probability = dict(Mission.PROBABILITY)
        if attribute == "billing_mode":
            if value in billingModes:
                mission.billing_mode = value
                mission.save()
                return HttpResponse(billingModes[value])
        elif attribute == "management_mode":
            if value in managementModes:
                mission.management_mode = value
                mission.save()
                return HttpResponse(managementModes[value])
        elif attribute == "probability":
            value = int(value)
            if value in probability:
                mission.probability = value
                mission.probability_auto = False
                mission.save()
                return HttpResponse(probability[value])
    # Not GET or POST ? Or not explicit attribute ?
    # Do not answer to garbage question, just return
    return


@pydici_non_public
@pydici_feature("staffing")
def mission_contacts(request, mission_id):
    """Mission contacts: business, work, administrative
    This views is intended to be called in ajax"""

    mission = Mission.objects.get(id=mission_id)
    if request.method == "POST":
        form = MissionContactsForm(request.POST, instance=mission)
        if form.is_valid():
            form.save()

    # Unbound form
    form = MissionContactsForm(instance=mission)
    missionContacts = mission.contacts.select_related().order_by("company")
    return render(request, "staffing/mission_contacts.html",
                  {"mission": mission,
                   "mission_contacts": missionContacts,
                   "mission_contact_form": form})


class MissionUpdate(PydiciNonPublicdMixin, UpdateView):
    model = Mission
    template_name = "core/form.html"
    form_class = MissionForm

    def get_success_url(self):
        return self.request.GET.get('return_to', False) or reverse_lazy("staffing:mission_home", args=[self.object.id, ])


@pydici_non_public
@pydici_feature("staffing_mass")
def optimise_pdc(request):
    """Propose optimised mission staffing according to business rules"""
    if date.today().day  > 20:
        start_date = nextMonth(date.today())
    else:
        start_date = date.today().replace(day=1)
    staffing_dates = [(i, formats.date_format(i, format="b y")) for i in
                      staffingDates(format="datetime", n=8, minDate=start_date)]
    scores_data = []
    total_score = -1
    results = []
    missions_remaining_results = []
    error = ""
    MissionOptimiserFormset = formset_factory(MissionOptimiserForm, extra=3, can_delete=True)
    solver = None

    if request.method == "POST":
        form = OptimiserForm(request.POST, subsidiary=get_subsidiary_from_session(request))
        formset = MissionOptimiserFormset(request.POST, form_kwargs={"staffing_dates": staffing_dates})
        if form.is_valid() and formset.is_valid():
            # Process the data in form.cleaned_data
            solver_param = {"director_quota": int(form["director_quota"].value()),
                            "senior_quota": int(form["senior_quota"].value()),
                            "newbie_quota": int(form["newbie_quota"].value()),
                            "planning_weight": int(form["planning_weight"].value()),
                            "freetime_weight": int(form["freetime_weight"].value()),
                            "mission_per_people_weight": int(form["mission_per_people_weight"].value()),
                            "people_per_mission_weight": int(form["people_per_mission_weight"].value()),}
            missions_charge = {}
            predefined_assignment = {}
            exclusions = {}
            missions_boundaries = {}
            missions = []
            missions_id = []
            for mission_form in formset.cleaned_data:
                if mission_form and not mission_form["DELETE"]:
                    missions_charge[mission_form["mission"].mission_id()] = {month[1]:mission_form["charge_%s" % month[1]] or 0 for month in staffing_dates}
                    missions_id.append(mission_form["mission"].mission_id())
                    missions.append(mission_form["mission"])
                    missions_boundaries[mission_form["mission"].mission_id()] = {"start": formats.date_format(mission_form["mission"].start_date, format="b y") if mission_form["mission"].start_date else None,
                                                                                 "end": formats.date_format(mission_form["mission"].end_date, format="b y") if mission_form["mission"].end_date else None}
                    if mission_form["predefined_assignment"]:
                        predefined_assignment[mission_form["mission"].mission_id()] = [c.trigramme for c in mission_form["predefined_assignment"]]
                        if not set(c.trigramme for c in mission_form["predefined_assignment"]).issubset(set(c.trigramme for c in form.cleaned_data["consultants"])):
                            error = _("Predefined assignment must be in consultant list")
                    if mission_form["exclusions"]:
                        exclusions[mission_form["mission"].mission_id()] = [c.trigramme for c in mission_form["exclusions"]]
                        if not set(c.trigramme for c in mission_form["exclusions"]).issubset(set(c.trigramme for c in form.cleaned_data["consultants"])):
                            error = _("Excluded consultant must be in consultant list")

            consultants_freetime = compute_consultant_freetime(form.cleaned_data["consultants"], missions, staffing_dates, projections=form.cleaned_data["projections"])
            consultant_rates = compute_consultant_rates(form.cleaned_data["consultants"], missions)
            missions_remaining = {m.mission_id():int(1000 * m.remaining()) for m in missions}
            if not error:
                solver, status, scores, staffing = solve_pdc([c.trigramme for c in form.cleaned_data["consultants"]],
                                                             [c.trigramme for c in form.cleaned_data["consultants"] if OPTIM_NEWBIE_SENIOR_LIMIT < c.profil.level < OPTIM_SENIOR_DIRECTOR_LIMIT],
                                                             [c.trigramme for c in form.cleaned_data["consultants"] if c.profil.level >= OPTIM_SENIOR_DIRECTOR_LIMIT],
                                                             missions_id, [month[1] for month in staffing_dates],
                                                             missions_charge, missions_remaining, missions_boundaries, consultants_freetime,
                                                             predefined_assignment, exclusions, consultant_rates, solver_param)
                if status:
                    scores_data = [(score.Name(), solver.Value(score)) for score in scores]
                    total_score = sum(solver.Value(score) for score in scores)
                    results, missions_remaining_results = solver_solution_format(solver, staffing, form.cleaned_data["consultants"], missions, staffing_dates,
                                                                                 missions_charge, consultants_freetime, consultant_rates)

                    if "action_update" in request.POST:
                        solver_apply_forecast(solver, staffing, form.cleaned_data["consultants"], missions, staffing_dates, request.user)
                else:
                    error = _("There's no solution. Add consultants, remove mission, exclusions or relax experience ratio constraint")
            # recreate a new formset for further editing with updated charge, based on previous one, removing previous extra forms
            formset = MissionOptimiserFormset(initial=[i for i in formset.cleaned_data if i and not i["DELETE"]], form_kwargs={"staffing_dates": staffing_dates})
            # recreate a new form for further editing with updated consultants list.
            form = OptimiserForm(initial=form.cleaned_data, subsidiary=get_subsidiary_from_session(request))
    else:
        # An unbound form with optional initial data
        consultants = []
        missions = []
        form_initial_extra = {}
        formset_initial_extra = {}
        try:
            if "consultant_missions" in request.GET:
                consultant = Consultant.objects.get(id=int(request.GET["consultant_missions"]))
                missions = [m for m in consultant.active_missions() if m.nature == "PROD" ]
                consultants = [consultant]
                form_initial_extra["newbie_quota"] = 0
                form_initial_extra["senior_quota"] = 0
                form_initial_extra["director_quota"] = 0
            if "missions" in request.GET:
                missions = [Mission.objects.get(id=int(m)) for m in request.GET.getlist("missions")]
                # complete consultants list with already staffed people
                [consultants.extend(m.consultants()) for m in missions]
                form_initial_extra["people_per_mission_weight"] = 0
                form_initial_extra["mission_per_people_weight"] = 0
                form_initial_extra["planning_weight"] = 2
                formset_initial_extra["predefined_assignment"] = {{"predefined_assignment": m.consultants()} for m in missions}
            if "consultants" in request.GET:
                consultants = [Consultant.objects.get(trigramme=c) for c in request.GET.getlist("consultants")]
        except Exception:
            pass # User give garbage as in put
        # Create form and formset with optional initial data
        form = OptimiserForm(initial={"consultants": consultants, **form_initial_extra}, subsidiary=get_subsidiary_from_session(request))
        formset = MissionOptimiserFormset(form_kwargs={"staffing_dates": staffing_dates},
                                          initial=[{"mission":m } for m in missions], **formset_initial_extra)

    return render(request, "staffing/optimise_pdc.html",
                  {"form": form,
                   "formset": formset,
                   "formset_helper": MissionOptimiserFormsetHelper(),
                   "scores": scores_data,
                   "total_score": total_score,
                   "results": results,
                   "missions_remaining_results": missions_remaining_results,
                   "error": error,
                   "solver" : solver,
                   "staffing_dates": staffing_dates})


@pydici_non_public
@pydici_feature("reports")
@cache_page(60 * 60 * 24)
def turnover_pivotable(request, start_year=None, end_year=None):
    """Turnover analysis (per people and mission) based on timesheet production"""
    data = []
    month = int(get_parameter("FISCAL_YEAR_MONTH"))
    missions = Mission.objects.filter(nature="PROD")
    total_turnover = defaultdict(int)

    if not missions:
        return HttpResponse()

    subsidiaries = Subsidiary.objects.all()
    current_subsidiary = get_subsidiary_from_session(request)
    if current_subsidiary:
        subsidiaries = subsidiaries.filter(id=current_subsidiary.id)

    years = get_fiscal_years_from_qs(missions, "lead__creation_date")

    if start_year is None:
        if years:
            year = years[-1]
        else:
            year = date.today().year
    else:
        year = int(start_year[0:4])

    if end_year is None:
        span = 1
    else:
        span = int(end_year[0:4]) - year
        span = min(span, 5)
        span = max(span, 1)

    start = date(year, month, 1)
    end = date(year + span, month, 1)

    missions = missions.filter(timesheet__working_date__gte=start, timesheet__working_date__lt=end)
    missions = missions.distinct()
    missions = missions.select_related("responsible", "lead__client__contact", "lead__client__organisation__company", "subsidiary",
                         "lead__business_broker__company", "lead__business_broker__contact", "marketing_product")

    for mission in missions:
        mission_data = {_("deal id"): mission.lead.deal_id if mission.lead else mission.id,
                        _("name"): mission.short_name(),
                        _("client organisation"): str(mission.lead.client.organisation) if mission.lead else "-",
                        _("client company"): str(mission.lead.client.organisation.company) if mission.lead else "-",
                        _("responsible"): str(mission.responsible),
                        _("billing mode"): mission.get_billing_mode_display(),
                        _("broker"): str(mission.lead.business_broker or _("Direct")) if mission.lead else _("Direct"),
                        _("subsidiary"): str(mission.subsidiary),
                        _("Marketing product"): mission.marketing_product.description if mission.marketing_product else _("Undefined"),
                        _("Business sector"): mission.lead.client.organisation.business_sector.name if mission.lead and mission.lead.client.organisation.business_sector else _("Undefined"),
                        _("Renewal"): mission.lead.renewal if mission.lead else _("Undefined")}
        for month in mission.timesheet_set.dates("working_date", "month", order="ASC"):
            fiscal_year = get_fiscal_year(month)
            if year != "all" and (month < start or month >= end):
                continue  # Skip mission if outside period
            next_month = nextMonth(month)
            if (current_subsidiary and current_subsidiary.id == mission.subsidiary.id) or current_subsidiary is None:
                mission_month_data = mission_data.copy()
                own_days, own_turnover = mission.done_work_period(month, next_month, include_external_subcontractor=False,
                                                                               include_internal_subcontractor=False)
                days_with_external_subcontractor, turnover_with_external_subcontractor = mission.done_work_period(month, next_month,
                                                                                    include_external_subcontractor=True,
                                                                                    include_internal_subcontractor=False)
                days_with_internal_subcontractor, turnover_with_internal_subcontractor = mission.done_work_period(month, next_month,
                                                                                    include_external_subcontractor=False,
                                                                                    include_internal_subcontractor=True)
                mission_month_data[_("turnover (€)")] = turnover_with_external_subcontractor + turnover_with_internal_subcontractor - own_turnover
                mission_month_data[_("days")] = days_with_external_subcontractor + days_with_internal_subcontractor - own_days
                mission_month_data[_("external subcontractor turnover (€)")] = turnover_with_external_subcontractor - own_turnover
                mission_month_data[_("external subcontractor days")] = days_with_external_subcontractor - own_days
                mission_month_data[_("internal subcontractor turnover (€)")] = turnover_with_internal_subcontractor - own_turnover
                mission_month_data[_("internal subcontractor days")] = days_with_internal_subcontractor - own_days
                mission_month_data[_("own turnover (€)")] = own_turnover
                mission_month_data[_("own days")] = own_days
                mission_month_data[_("month")] = month.isoformat()
                mission_month_data[_("fiscal year")] = fiscal_year
                data.append(mission_month_data)
                total_turnover[mission_month_data[_("client company")]] += mission_month_data[_("turnover (€)")]
            # Handle internal subcontractor for this mission
            for subsidiary in subsidiaries.exclude(id=mission.subsidiary_id):
                subsidiary_month_data = mission_data.copy()
                subsidiary_month_data[_("subsidiary")] = str(subsidiary)
                subsidiary_month_data[_("month")] = month.isoformat()
                subsidiary_month_data[_("fiscal year")] = fiscal_year
                subsidiary_turnover = int(mission.done_work_period(month, next_month, include_external_subcontractor=False,
                                                                   filter_on_subsidiary=subsidiary)[1])
                if subsidiary_turnover > 0:
                    subsidiary_month_data[_("own turnover (€)")] = subsidiary_turnover
                    data.append(subsidiary_month_data)

    # Mark top companies
    top_companies = [k for k,v in sorted(total_turnover.items(), key=lambda item: item[1], reverse=True)][:8]
    for d in data:
        if d[_("client company")] in top_companies:
            d[_("top client company")] = d[_("client company")]
        else:
            d[_("top client company")] = _("others")

    return render(request, "staffing/turnover_pivotable.html", { "data": json.dumps(data),
                                                    "derivedAttributes": "{}",
                                                    "start_date": start,
                                                    "end_date": end})


@pydici_non_public
@pydici_feature("reports")
def lunch_tickets_pivotable(request):
    """report due tickets on last 12 months
    We consider working days of current month and holidays and days without tickets of previous one"""
    data = []
    start_date = (date.today() - timedelta(30*12)).replace(day=1)

    no_tickets = LunchTicket.objects.filter(lunch_date__gte=start_date, no_ticket=True).annotate(month=TruncMonth("lunch_date")).order_by()
    no_tickets = no_tickets.values("month", "consultant").annotate(Count("id"))
    no_tickets = {(i["consultant"], i["month"]): i["id__count"] for i in no_tickets}  # Switch to dict with (consultant, month) as key

    timesheets = Timesheet.objects.filter(working_date__gte=start_date, working_date__lt=nextMonth(date.today().replace(day=1)), mission__nature="HOLIDAYS")
    timesheets = timesheets.annotate(month=TruncMonth("working_date"))
    timesheets = timesheets.order_by().values("month", "consultant__name", "consultant_id", "consultant__company__name")
    days_off = timesheets.filter(charge__gte=0.5).annotate(Count("id")) # Each days beyond half is counted as 1
    days_off = {(i["consultant_id"], i["month"]): i["id__count"] for i in days_off}  # Switch to dict with (consultant, month) as key

    holidays_days = PublicHoliday.objects.filter(day__gte=start_date).values_list("day", flat=True)
    month = start_date
    w_days = {}
    while month < date.today():
        next_month = nextMonth(month)
        w_days = working_days(next_month, holidays=holidays_days)
        current_month_timesheet = Timesheet.objects.filter(working_date__gte=month, working_date__lt=next_month, consultant__subcontractor=False).order_by()
        consultants = current_month_timesheet.values("consultant_id", "consultant__name", "consultant__company__name").distinct()
        for consultant in consultants:
            item = {}
            item[_("month")] = next_month.isoformat()
            item[_("consultant")] = consultant["consultant__name"]
            item[_("subsidiary")] = consultant["consultant__company__name"]
            item[_("days off previous month")] = days_off.get((consultant["consultant_id"], month), 0)
            item[_("days without tickets previous month")] = no_tickets.get((consultant["consultant_id"], month), 0)
            item[_("deserved tickets")] = w_days - item[_("days off previous month")]  - item[_("days without tickets previous month")]
            data.append(item)
        # Increment month for next loop
        month = next_month

    # LunchTicket.
    return render(request, "staffing/lunch_tickets_pivotable.html", {"data": json.dumps(data),
                                                                "derivedAttributes": "{}"})


@pydici_non_public
@pydici_feature("reports")
@cache_page(60 * 60 * 24)
def graph_timesheet_rates_bar(request):
    """Nice graph bar of timesheet prod/holidays/nonprod rates. Can be filtered with ConsultantFilter.
    @todo: per year, with start-end date"""
    data = {}  # Graph data
    natures = [i[0] for i in Mission.MISSION_NATURE]  # Mission natures id
    natures_label = [i[1] for i in Mission.MISSION_NATURE]  # Mission natures label
    nature_data = {}
    holiday_days = [h.day for h in  PublicHoliday.objects.all()]
    graph_data = []
    tags = None
    if "tag" in request.GET:
        tags = [int(i) for i in request.GET.getlist("tag")]

    wished_tags = None
    if "wish-tag" in request.GET:
        wished_tags = [int(i) for i in request.GET.getlist("wish-tag")]

    # Create dict per mission nature
    for nature in natures:
        data[nature] = {}

    # Compute date data
    timesheetStartDate = (date.today() - 3 * timedelta(365)).replace(day=1)  # Last three years
    timesheetEndDate = date.today()

    # Filter on consultant request params
    pf = PersistentFilters(request)
    consultants = ConsultantFilter(pf.filter_data(ConsultantFilter), request=request).qs
    if tags:
        for tag in tags:
            consultants = consultants.filter(tagged_items__tag__id=tag, tagged_items__nature="1_KNOWLEDGE")
    if wished_tags:
        for tag in wished_tags:
            consultants = consultants.filter(tagged_items__tag__id=tag, tagged_items__nature="2_WISH")

    consultants = consultants.distinct()

    timesheets = Timesheet.objects.filter(consultant__in=consultants)

    timesheets = timesheets.filter(consultant__productive=True,
                                   working_date__gt=timesheetStartDate,
                                   working_date__lt=timesheetEndDate).select_related()

    timesheetMonths = timesheets.dates("working_date", "month")
    isoTimesheetMonths = [d.isoformat() for d in timesheetMonths]

    if not timesheetMonths:
        return HttpResponse('')

    nConsultant = dict(timesheets.annotate(month=TruncMonth("working_date")).values_list("month").annotate(Count("consultant__id", distinct=True)).order_by())

    for nature, label in zip(natures, natures_label):
        nature_data[nature] = []
        data = dict(timesheets.filter(mission__nature=nature).annotate(month=TruncMonth("working_date")).values_list("month").annotate(Sum("charge")).order_by("month"))
        for month in timesheetMonths:
            nature_data[nature].append(round(100 * data.get(month, 0) / (working_days(month, holiday_days) * nConsultant.get(month, 1)), 1))
        graph_data.append([label] + nature_data[nature])

    prodRate = []
    for prod, nonprod in zip(nature_data["PROD"], nature_data["NONPROD"]):
        if (prod + nonprod) > 0:
            prodRate.append("%.1f" % (100 * prod / (prod + nonprod)))
        else:
            prodRate.append("0")

    graph_data.append([_("production rate")] + prodRate)
    graph_data.append(["x"] + isoTimesheetMonths)

    return render(request, "staffing/graph_timesheet_rates_bar.html",
                  {"graph_data": json.dumps(graph_data),
                   "natures_display": natures_label,
                   "series_colors": COLORS[:3] + ['#333'],  # Use grey for prod rate to ease readibility
                   "user": request.user})


@pydici_non_public
@cache_page(60 * 60 * 24)
def graph_profile_rates(request):
    """Sale rate per profil. Can be filtered with ConsultantFilter."""
    #TODO: add start/end timeframe
    graph_data = []
    turnover = {}
    nDays = {}
    avgDailyRate = {}
    globalDailyRate = []
    isoTimesheetMonths = []
    timesheetStartDate = (date.today() - 3 * timedelta(365)).replace(day=1)  # Last three years
    timesheetEndDate = nextMonth(date.today())  # First day of next month
    profils = dict(ConsultantProfile.objects.all().values_list("id", "name"))  # Consultant Profiles

    tags = None
    if "tag" in request.GET:
        tags = [int(i) for i in request.GET.getlist("tag")]

    wished_tags = None
    if "wish-tag" in request.GET:
        wished_tags = [int(i) for i in request.GET.getlist("wish-tag")]

    # Filter on consultant request params
    pf = PersistentFilters(request)
    consultantFilter = ConsultantFilter(pf.filter_data(ConsultantFilter), request=request)

    consultants = consultantFilter.qs.filter(productive=True,
                                            timesheet__working_date__gte=timesheetStartDate,
                                            timesheet__working_date__lt=timesheetEndDate)

    if tags:
        for tag in tags:
            consultants = consultants.filter(tagged_items__tag__id=tag, tagged_items__nature="1_KNOWLEDGE")
    if wished_tags:
        for tag in wished_tags:
            consultants = consultants.filter(tagged_items__tag__id=tag, tagged_items__nature="2_WISH")

    consultants = consultants.distinct()

    for profil, profilName in profils.items():
        nDays[profil] = {}
        turnover[profil] = {}
        avgDailyRate[profil] = {}

    month = timesheetStartDate
    while month < timesheetEndDate:
        upperBound = min(date.today(), nextMonth(month))
        isoTimesheetMonths.append(month.isoformat())
        monthGlobalNDays = 0
        monthGlobalTurnover = 0
        for consultant in consultants:
            if month not in nDays[consultant.profil_id]:
                nDays[consultant.profil.id][month] = 0
            if month not in turnover[consultant.profil_id]:
                turnover[consultant.profil_id][month] = 0
            nDays[consultant.profil_id][month] += Timesheet.objects.filter(consultant=consultant, working_date__gte=month, working_date__lt=upperBound, mission__nature="PROD").aggregate(Sum("charge"))["charge__sum"] or 0
            turnover[consultant.profil_id][month] += consultant.get_turnover(month, upperBound)

        for profil, profilName in profils.items():
            if profil in nDays:
                try:
                    avgDailyRate[profil][month] = round(turnover[profil][month] / nDays[profil][month])
                    monthGlobalNDays += nDays[profil][month]
                    monthGlobalTurnover += turnover[profil][month]
                except (KeyError, ZeroDivisionError):
                    avgDailyRate[profil][month] = None
        if monthGlobalNDays > 0 :
            globalDailyRate.append(round(monthGlobalTurnover / monthGlobalNDays))
        else:
            globalDailyRate.append(None)
        month = nextMonth(month)

    if not isoTimesheetMonths or set(globalDailyRate) == {None}:
        return HttpResponse('')

    graph_data.append(["x"] + isoTimesheetMonths)

    # Compute per profil
    for profil, profilName in profils.items():
        data = [profilName]
        month = timesheetStartDate
        while month < timesheetEndDate:
            data.append(avgDailyRate[profil][month])
            month = nextMonth(month)
        graph_data.append(data)

    graph_data.append([_("Global"), *globalDailyRate ])

    return render(request, "staffing/graph_profile_rates.html",
              {"graph_data": json.dumps(graph_data),
               "series_colors": COLORS,
               "user": request.user})


@pydici_non_public
@cache_page(60 * 60 * 4)
def graph_consultant_rates(request, consultant_id):
    """Nice graph of consultant rates"""
    dailyRateData = []  # Consultant daily rate data
    dailyRateObj = []  # daily rate objective for month
    prodRateData = []  # Consultant production rate data
    prodRateObj = []  # production rate objective for month
    isoRateDates = []  # List of date in iso format for daily rates data
    isoProdDates = []  # List of date in iso format for production rates data
    consultant = Consultant.objects.get(id=consultant_id)
    startDate = (date.today() - timedelta(24 * 30)).replace(day=1)

    timesheets = Timesheet.objects.filter(consultant=consultant, charge__gt=0, working_date__gte=startDate, working_date__lt=nextMonth(date.today()))
    kdates = list(timesheets.dates("working_date", "month"))

    if len(kdates) == 0:
        return HttpResponse("")

    # Avg daily rate / month and objective rate
    for refDate in kdates:
        next_month = nextMonth(refDate)
        prodRate = consultant.get_production_rate(refDate, next_month)
        if prodRate:
            prodRateData.append(round(100 * prodRate, 1))
            isoProdDates.append(refDate.isoformat())
        wdays = Timesheet.objects.filter(consultant=consultant, working_date__gte=refDate, working_date__lt=next_month, mission__nature="PROD").aggregate(Sum("charge"))["charge__sum"]
        if wdays:
            turnover = consultant.get_turnover(refDate, next_month)
            dailyRateData.append(int(turnover / wdays))
            isoRateDates.append(refDate.isoformat())
        rate = consultant.get_rate_objective(working_date=refDate, rate_type="DAILY_RATE")
        if rate and wdays:
            dailyRateObj.append(rate.rate)
        rate = consultant.get_rate_objective(working_date=refDate, rate_type="PROD_RATE")
        if rate and wdays:
            prodRateObj.append(rate.rate)

    graph_data = [
        ["x_daily_rate"] + isoRateDates,
        ["x_prod_rate"] + isoProdDates,
        ["y_daily_rate"] + dailyRateData,
        ["y_prod_rate"] + prodRateData,
        ["y_daily_rate_obj"] + dailyRateObj,
        ["y_prod_rate_obj"] + prodRateObj,
    ]

    return render(request, "staffing/graph_consultant_rate.html",
                  {"graph_data": json.dumps(graph_data),
                   "user": request.user})

@pydici_non_public
@pydici_feature("leads")
@cache_page(60 * 60 * 24)
def graph_work_backlog(request):
    """Evaluate current missions and lead backlog expressed in month of team production"""
    subsidiary = get_subsidiary_from_session(request)
    graph_data = []
    backlog = {"won": 0, "sent": 0, "commercial": 0}
    backlog_max = 0
    capacity = 0
    today = date.today()
    month = today.replace(day=1)
    next_month = nextMonth(month)
    # estimate won backlog
    missions_qs = Mission.objects.filter(active=True, nature="PROD", price__gt=0)
    if subsidiary:
        missions_qs = missions_qs.filter(subsidiary=subsidiary)
    for backlog_name, missions in (("won", missions_qs.filter(lead__state="WON")), ("sent", missions_qs.exclude(lead__state="WON"))):
        for mission in missions:
            _done_days, done_amount = mission.done_work_period(None, today)
            backlog[backlog_name] += float((mission.price or 0) * 1000) - done_amount

    # Estimate capacity based on current month and two previous month
    capacity_start_date = previousMonth(previousMonth(month))
    holidays_days = PublicHoliday.objects.filter(day__gte=capacity_start_date, day__lte=next_month).values_list("day", flat=True)
    month_days = 0
    for m in (previousMonth(previousMonth(month)), previousMonth(month), month):
        month_days += working_days(month, holidays=holidays_days)
    consultant_holidays = dict(Timesheet.objects.filter(mission__nature="HOLIDAYS", working_date__gte=capacity_start_date, working_date__lt=next_month).order_by("consultant").values_list("consultant").annotate(Sum("charge")))
    consultants = Consultant.objects.filter(active=True, productive=True)
    if subsidiary:
        consultants = consultants.filter(company=subsidiary)
    for consultant in consultants:
        try:
            daily_rate_obj = consultant.get_rate_objective(working_date=month, rate_type="DAILY_RATE").rate
            prod_rate_obj = float(
                consultant.get_rate_objective(working_date=month, rate_type="PROD_RATE").rate) / 100
            capacity += daily_rate_obj * prod_rate_obj * (month_days - consultant_holidays.get(consultant.id ,0))
        except AttributeError:
            pass  # At least one rate objective is missing
    # Average capacity for one month
    capacity = capacity / 3
    # Active leads without missions
    leads_qs = Lead.objects.active()
    if subsidiary:
        leads_qs = leads_qs.filter(subsidiary=subsidiary)
    backlog["commercial"] = float(leads_qs.annotate(count=Count("mission")).filter(count=0).aggregate(Sum("sales")).get("sales__sum", 0) or 0) * 1000

    if capacity > 0:
        graph_data.append([_("commercial backlog"), round(backlog["commercial"]/capacity, 1) ])
        graph_data.append([_("planned backlog"), round(backlog["sent"]/capacity, 1) ])
        graph_data.append([_("won backlog"), round(backlog["won"]/capacity, 1) ])
        backlog_max = max(4, *[i[1] for i in graph_data])
    else:
        return HttpResponse()

    return render(request, "staffing/graph_mission_backlog.html",
                  {"work_backlog_data": json.dumps(graph_data),
                   "backlog_max": backlog_max,
                   "user": request.user})
