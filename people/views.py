"""
Pydici people views. Http request are processed here.
@author: Sébastien Renard (sebastien.renard@digitalfox.org)
@license: AGPL v3 or newer (http://www.gnu.org/licenses/agpl-3.0.html)
"""
from datetime import date, datetime, timedelta
import json
from dataclasses import dataclass

from django.shortcuts import render, redirect
from django.http import Http404, HttpResponseRedirect, HttpResponse
from django.urls import reverse
from django.views.decorators.cache import cache_page
from django.utils.translation import gettext as _
from django.db.models import Count, Sum, Min, F, Avg, Q
from django.db.models.functions import TruncMonth
from django.db.transaction import atomic
from django.conf import settings
from django.contrib.contenttypes.models import ContentType

from people.models import Consultant
from crm.models import Company
from crm.utils import get_subsidiary_from_session
from staffing.models import PublicHoliday, Mission, Timesheet, FinancialCondition
from core.decorator import pydici_non_public, pydici_subcontractor, pydici_feature
from core.utils import working_days, previousMonth, nextMonth, COLORS, user_has_feature
from core.persistent_filters import PersistentFilters
from people.utils import subcontractor_is_user, can_manage_tags
from people.forms import ConsultantTagForm
from people.filters import ConsultantFilter, ConsultantFilterFormHelper
from crm.models import Subsidiary
from leads.models import Lead, Activity
from core.models import Tag, TaggedItem


def _consultant_home(request, consultant):
    if not subcontractor_is_user(consultant, request.user):
        # subcontractor cannot see other people page
        return HttpResponseRedirect(reverse("core:forbidden"))

    return render(request, 'people/consultant.html',
                  {"consultant": consultant,
                   "user": request.user})


def consultant_home_by_id(request, consultant_id):
    """Home page of consultant - this page loads all others mission sub-pages"""
    return _consultant_home(request, Consultant.objects.get(id=consultant_id))


def consultant_home(request, consultant_trigramme):
    """Home page of consultant - this page loads all others mission sub-pages"""
    try:
        consultant = Consultant.objects.get(trigramme__iexact=consultant_trigramme)
        return _consultant_home(request, consultant)
    except Consultant.DoesNotExist:
        raise Http404


@pydici_non_public
def consultant_detail(request, consultant_id):
    """Summary page of consultant activity"""
    if not request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest':
        # This view should only be accessed by ajax request. Redirect lost users
        return redirect("people:consultant_home_by_id", consultant_id)
    try:
        consultant = Consultant.objects.get(id=consultant_id)
        staff = consultant.team(only_active=True)
        month = date.today().replace(day=1)
        # Compute consultant current production mission based on forecast and responsibility
        missions = consultant.current_missions().filter(nature="PROD")
        # Identify staled missions that may need new staffing or archiving
        staled_missions = [m for m in missions.filter(Q(end_date__lt=date.today()) | Q(end_date__isnull=True)) if m.no_more_staffing_since()]
        # Timesheet donut data
        holidays = [h.day for h in PublicHoliday.objects.all()]
        month_days = working_days(month, holidays, upToToday=False)
        done_days = consultant.done_days()
        late = working_days(month, holidays, upToToday=True) - done_days
        if late < 0:
            late = 0  # Don't warn user if timesheet is ok !
        # Forecast donut data
        forecasted = consultant.forecasted_days()
        to_be_done = month_days - late - done_days
        forecasting_balance = month_days - forecasted
        if forecasting_balance < 0:
            overhead = -forecasting_balance
            missing = 0
        else:
            overhead = 0
            missing = forecasting_balance
        # Turnover
        monthTurnover = consultant.get_turnover(month)
        lastMonthTurnover = None
        day = date.today().day
        while lastMonthTurnover is None:
            try:
                lastMonthTurnover = consultant.get_turnover(previousMonth(month), previousMonth(month).replace(day=day))  # Turnover for last month up to the same day
            except ValueError:
                # Corner case, last month has fewer days than current one. Go back one day and try again till it works.
                lastMonthTurnover = None
                day -= 1
        if lastMonthTurnover:
            turnoverVariation = 100 * (monthTurnover - lastMonthTurnover) / lastMonthTurnover
        else:
            turnoverVariation = 100
        # Daily rate
        fc = consultant.get_financial_conditions(month, nextMonth(month))
        if fc:
            daily_rate = int(sum([rate * days for rate, days in fc]) / sum([days for rate, days in fc]))
        else:
            daily_rate = 0
        daily_rate_objective = consultant.get_rate_objective(working_date=month, rate_type="DAILY_RATE")
        if daily_rate_objective:
            daily_rate_objective = daily_rate_objective.rate
        else:
            daily_rate_objective = daily_rate
        if daily_rate > daily_rate_objective:
            daily_overhead = daily_rate - daily_rate_objective
            daily_missing = 0
            daily_rate -= daily_overhead
        else:
            daily_overhead = 0
            daily_missing = daily_rate_objective - daily_rate
        # Production rate
        prod_rate = round(100 * consultant.get_production_rate(month, nextMonth(month)), 1)
        prod_rate_objective = consultant.get_rate_objective(working_date=month, rate_type="PROD_RATE")
        if prod_rate_objective:
            prod_rate_objective = prod_rate_objective.rate
        else:
            prod_rate_objective = prod_rate
        if prod_rate > prod_rate_objective:
            prod_overhead = round(prod_rate - prod_rate_objective, 1)
            prod_missing = 0
            prod_rate -= prod_overhead
        else:
            prod_overhead = 0
            prod_missing = round(prod_rate_objective - prod_rate, 1)
    except Consultant.DoesNotExist:
        raise Http404
    return render(request, "people/consultant_detail.html",
                  {"consultant": consultant,
                   "staff": staff,
                   "missions": missions,
                   "staled_missions": staled_missions,
                   "business_territory": Company.objects.filter(businessOwner=consultant),
                   "leads_as_responsible": consultant.active_leads(),
                   "leads_as_staffee": consultant.lead_set.active(),
                   "commercial_activities": Activity.objects.filter(responsible=consultant, state="TODO_PLANNED"),
                   "done_days": done_days,
                   "late": late,
                   "to_be_done": to_be_done,
                   "forecasted": forecasted,
                   "missing": missing,
                   "overhead": overhead,
                   "prod_rate": prod_rate,
                   "prod_overhead": prod_overhead,
                   "prod_missing": prod_missing,
                   "daily_rate": daily_rate,
                   "daily_overhead": daily_overhead,
                   "daily_missing": daily_missing,
                   "month_days": month_days,
                   "forecasting_balance": forecasting_balance,
                   "month_turnover": monthTurnover,
                   "turnover_variation": turnoverVariation,
                   "user": request.user})


@pydici_subcontractor
def subcontractor_detail(request, consultant_id):
    """This is the subcontractor home page"""
    try:
        consultant = Consultant.objects.get(id=consultant_id)
    except Consultant.DoesNotExist:
        raise Http404
    if not consultant.subcontractor:
        raise Http404
    if not subcontractor_is_user(consultant, request.user):
        # A subcontractor can only access its own page
        return HttpResponseRedirect(reverse("core:forbidden"))
    missions = consultant.active_missions().filter(nature="PROD").filter(probability=100)
    companies = Company.objects.filter(clientorganisation__client__lead__mission__timesheet__consultant=consultant).distinct()
    leads_as_staffee = consultant.lead_set.active()
    return render(request, "people/subcontractor_detail.html",
                  {"consultant": consultant,
                   "missions": missions,
                   "companies": companies,
                   "leads_as_staffee": leads_as_staffee,
                   "user": request.user})


@pydici_non_public
def consultants_tasks(request):
    """display all active consultants tasks"""
    subsidiary = get_subsidiary_from_session(request)
    pf = PersistentFilters(request)
    consultant_filter = ConsultantFilter(pf.filter_data(ConsultantFilter), request=request)
    consultants = consultant_filter.qs.filter(active=True, subcontractor=False)
    if subsidiary:
        consultants = consultants.filter(company=subsidiary)
    return render(request, "people/consultants_tasks.html",
                  {"consultants": consultants,
                   "filter": consultant_filter,
                   "filter_form_helper": ConsultantFilterFormHelper()})


@pydici_non_public
@pydici_feature("reports")
def consultant_pivotable(request, consultant_id=None):
    """Pivot table for a given consultant with detail"""
    if not request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest':
        # This view should only be accessed by ajax request. Redirect lost users
        return redirect("people:consultant_home_by_id", consultant_id)
    data = []
    dateFormat = "%Y%m%d"
    startDate = endDate = None
    try:
        startDate = request.GET.get("start")
        endDate = request.GET.get("end", None)
        if startDate:
            startDate = datetime.strptime(startDate, dateFormat)
        else:
            startDate = datetime.now() - timedelta(365)  # Default to 1 year.
        if endDate:
            endDate = datetime.strptime(endDate, dateFormat)
        else:
            endDate = datetime.today()
    except ValueError:
        pass

    try:
        consultant = Consultant.objects.get(id=consultant_id)
    except Consultant.DoesNotExist:
        raise Http404()

    # Get all missions where this consultant was involved
    missions = Mission.objects.filter(Q(timesheet__consultant=consultant, timesheet__working_date__gte=startDate) |
                                      Q(staffing__consultant=consultant, staffing__staffing_date__gte=startDate))
    missions = missions.distinct()
    for mission in missions:
        missionData = mission.pivotable_data(startDate=startDate, endDate=endDate, filter_on_consultant=consultant)
        data.extend(missionData)

    return render(request, "people/consultant_pivotable.html", {"data": json.dumps(data),
                                                                "derivedAttributes": [],
                                                                "consultant": consultant,
                                                                "startDate": startDate,
                                                                "endDate": endDate })


@pydici_non_public
def consultant_achievements(request, consultant_id):
    """Fun consultants statistics"""
    if not request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest':
        # This view should only be accessed by ajax request. Redirect lost users
        return redirect("people:consultant_home_by_id", consultant_id)
    try:
        consultant = Consultant.objects.get(id=consultant_id)
    except Consultant.DoesNotExist:
        raise Http404

    @dataclass
    class Achievement:
        key: str
        name: str
        icon: str
        value: int
        link: str
        format: str = None
        level_name: str = ""
        level_color: str = "black"
        rank: int = 0

        def __post_init__(self):
            LEVEL_COLORS = ("#8bbdd8", "#83a3bd", "#7c789c", "#876089", "#6d4672")
            rank = -1
            for level_settings in settings.ACHIEVEMENTS.get(self.key, []):
                if self.value >= level_settings[1]:
                    self.level_name = level_settings[0]
                    rank += 1
            try:
                self.level_color = LEVEL_COLORS[rank]
            except IndexError:
                self.level_color = LEVEL_COLORS[-1]
            self.rank = rank + 1

        def value_repr(self):
            if self.format:
                return self.format % self.value
            else:
                return self.value

    achievements = []

    achievements.append(Achievement(key="MISSION_COUNT",
                                    name=_("Missions done"),
                                    icon="list-ul",
                                    value=Mission.objects.filter(nature="PROD", active=False, timesheet__consultant=consultant).distinct().count(),
                                    link="#goto_tab-missions"))

    achievements.append(Achievement(key="ACTIVE_MISSION_COUNT",
                                    name=_("Active missions count"),
                                    icon="list-ul",
                                    value=Mission.objects.filter(nature="PROD", active=True).filter(staffing__consultant=consultant).distinct().count(),
                                    link="#goto_tab-missions"))

    achievements.append(Achievement(key="TURNOVER",
                                    name=_("Turnover"),
                                    icon="calculator",
                                    value=(consultant.get_turnover() or 0)/1000,
                                    format="%i k€",
                                    link=reverse("staffing:turnover_pivotable")))

    achievements.append(Achievement(key="LAST_YEAR_TURNOVER",
                                    name=_("Turnover last 12 months"),
                                    icon="calculator",
                                    value=(consultant.get_turnover(start_date=(date.today() - timedelta(365)).replace(day=1)) or 0) / 1000,
                                    format="%i k€",
                                    link=reverse("staffing:turnover_pivotable")))

    longest_mission_qs = Timesheet.objects.filter(mission__nature="PROD", consultant=consultant).values("mission").annotate(Sum("charge")).order_by("charge__sum").last()
    if longest_mission_qs:
        achievements.append(Achievement(key="LONGEST_MISSION",
                                        name=_("Longest mission: %s") % Mission.objects.get(id=longest_mission_qs["mission"]),
                                        icon="hourglass",
                                        value= longest_mission_qs.get("charge__sum", 0),
                                        format=_("%i days"),
                                        link=reverse("staffing:mission_home", args=[longest_mission_qs["mission"], ])))

    longest_lead = Lead.objects.filter(state="WON", responsible=consultant).annotate(
        start=Min("mission__timesheet__working_date")).exclude(
        start=None).annotate(duration=F("start") - F("creation_date__date")).order_by("-duration").first()
    if longest_lead:
        achievements.append(Achievement(key="LONGEST_LEAD",
                                        name=_("Longest won lead: %s") % str(longest_lead),
                                        icon="hourglass",
                                        value=longest_lead.duration.days,
                                        format=_("%i days"),
                                        link=reverse("leads:detail", args=[longest_lead.id, ])))

    max_mission_per_month_qs = Mission.objects.filter(nature="PROD", timesheet__consultant=consultant)
    max_mission_per_month_qs = max_mission_per_month_qs.annotate(month=TruncMonth("timesheet__working_date")).values("month")
    max_mission_per_month_qs = max_mission_per_month_qs.annotate(Count("id", distinct=True)).order_by("id__count").last()
    if max_mission_per_month_qs:
        max_mission_per_month_link = reverse("people:consultant_home",
                                             args=[consultant.trigramme]) + "?year=%s&month=%s" % (
                                         max_mission_per_month_qs["month"].year,
                                         max_mission_per_month_qs["month"].month) + "#tab-timesheet"
        achievements.append(Achievement(key="MAX_MISSION_PER_MONTH",
                                        name=_("Max mission in one month (%s)") % max_mission_per_month_qs["month"].strftime("%m/%Y"),
                                        icon="list-nested",
                                        value=max_mission_per_month_qs["id__count"],
                                        link=max_mission_per_month_link))

    max_monthly_daily_rate = FinancialCondition.objects.filter(mission__lead__state="WON", consultant=consultant, mission__timesheet__consultant=consultant) \
        .exclude(mission__timesheet__working_date=None).annotate(month=TruncMonth("mission__timesheet__working_date")) \
        .values("month").annotate(Avg("daily_rate")).order_by("-daily_rate__avg").first()
    if max_monthly_daily_rate:
        achievements.append(Achievement(key="MAX_MONTHLY_DAILY_RATE",
                                        name=_("Max monthly daily rate (%s)") % max_monthly_daily_rate["month"].strftime("%m/%Y"),
                                        icon="calculator",
                                        value=max_monthly_daily_rate["daily_rate__avg"],
                                        format="%i €",
                                        link=reverse("staffing:rates_report") + "?step=month"))
    # TODO: nb of distinct client so far and number of client last 12 month
    # TODO number of missions last year

    return render(request, "people/consultant_achievements.html",
                  {"consultant": consultant,
                   "achievements": achievements})


@pydici_non_public
@pydici_feature("tag")
def consultant_profile(request, consultant_id):
    """Consultant tag management"""
    if not request.META.get('HTTP_X_REQUESTED_WITH') == 'XMLHttpRequest':
        # This view should only be accessed by ajax request. Redirect lost users
        return redirect("people:consultant_home_by_id", consultant_id)
    try:
        consultant = Consultant.objects.get(id=consultant_id)
    except Consultant.DoesNotExist:
        raise Http404

    read_only = True
    if user_has_feature(request.user, "tag_manager") or can_manage_tags(consultant, request.user):
        read_only = False

    return render(request, "people/consultant_profile.html",
                  {"consultant": consultant,
                   "consultant_tag_form": ConsultantTagForm(consultant=consultant),
                   "read_only": read_only,
                   "suggested_tags": consultant.suggested_tags(),
                   "tag_levels": [i[0] for i in TaggedItem.TAG_LEVEL_TYPES]})


@pydici_non_public
@pydici_feature("tag")
@atomic
def add_tag(request, consultant_id, tag_id=None, level=None):
    """Add a tag by id (PUT) to a consultant or create/update (through POST) a new one with optional level/wish attributes, attach it and return tag banner."""
    try:
        consultant = Consultant.objects.get(id=consultant_id)
    except Consultant.DoesNotExist:
        raise Http404

    if not can_manage_tags(consultant, request.user):
        return HttpResponseRedirect(reverse("core:forbidden"))

    if request.method == "POST":
        form = ConsultantTagForm(request.POST)
        if form.is_valid():
            ctype = ContentType.objects.get(model='Consultant')
            tags = form.cleaned_data["tag"]
            for tag in tags:
                # We need to delete existing tags before creating new ones to allow level overriding with respect to nature
                TaggedItem.objects.filter(tag=tag, object_id=consultant.id, content_type=ctype, nature=form.cleaned_data["nature"]).delete()
                TaggedItem.objects.update_or_create(tag=tag, object_id=consultant.id, content_type=ctype,
                    level=form.cleaned_data["level"], nature=form.cleaned_data["nature"])
            form = ConsultantTagForm(consultant=consultant)  # create a new unbound form for the next tag addition
    elif tag_id:  # PUT, we add an existing tag
        if not Tag.objects.filter(id=tag_id).exists():
            return HttpResponse(_("Invalid tag"), status=400)
        if level is None or level not in [i[0] for i in TaggedItem.TAG_LEVEL_TYPES]:
            return HttpResponse(_("Invalid level"), status=400)
        ctype = ContentType.objects.get(model='Consultant')
        #TODO: sanity check on level and tag_id
        TaggedItem.objects.filter(tag_id=tag_id, object_id=consultant.id, content_type=ctype, nature="1_KNOWLEDGE").delete()
        TaggedItem.objects.update_or_create(tag_id=tag_id, object_id=consultant.id, content_type=ctype, level=level, nature="1_KNOWLEDGE")
        form = ConsultantTagForm(consultant=consultant)

    else:
        return HttpResponse(_("No tag provided"), status=400)

    return render(request, "people/_tags_banner.html",
        {"consultant": consultant,
         "consultant_tag_form": form,
         "suggested_tags": consultant.suggested_tags(),
         "tag_levels": [i[0] for i in TaggedItem.TAG_LEVEL_TYPES] })


@pydici_non_public
@pydici_feature("tag")
def remove_tag(request, consultant_id, tag_id):
    """Remove a tag to a consultant and return tag banner"""
    try:
        tag = Tag.objects.get(id=tag_id)
        consultant = Consultant.objects.get(id=consultant_id)
        ctype = ContentType.objects.get(model='Consultant')
        nature = "2_WISH" if "wished" in request.GET else "1_KNOWLEDGE"
        if not can_manage_tags(consultant, request.user):
            return HttpResponseRedirect(reverse("core:forbidden"))
        TaggedItem.objects.filter(tag=tag, object_id=consultant.id, content_type=ctype, nature=nature).delete()
        # Delete any existing tag without nature (cleanup any previous weird state)
        TaggedItem.objects.filter(tag=tag, object_id=consultant.id, content_type=ctype, nature=None).delete()
    except (Tag.DoesNotExist, Consultant.DoesNotExist, TaggedItem.DoesNotExist):
        raise Http404
    return render(request, "people/_tags_banner.html",
        {"consultant": consultant,
         "consultant_tag_form": ConsultantTagForm(consultant=consultant),
         "suggested_tags": consultant.suggested_tags(),
         "tag_levels": [i[0] for i in TaggedItem.TAG_LEVEL_TYPES]})


@pydici_non_public
@cache_page(60 * 60 * 24)
def graph_people_count(request):
    """Active people count"""
    # TODO: add start/end timeframe
    graph_data = []
    iso_months = []
    start_date = (date.today() - 3 * timedelta(365)).replace(day=1)  # Last three years
    end_date = date.today().replace(day=1)
    consultants_count = {}
    subcontractors_count = {}

    consultants = Consultant.objects.filter(subcontractor=False, productive=True)
    subcontractors = Consultant.objects.filter(subcontractor=True, productive=True)

    subsidiary = get_subsidiary_from_session(request)
    if subsidiary:
        subsidiaries = [subsidiary,]
        consultants = consultants.filter(company=subsidiary)
        subcontractors = subcontractors.filter(timesheet__mission__subsidiary=subsidiary)
    else:
        subsidiaries = Subsidiary.objects.filter(mission__nature="PROD").distinct()
        subsidiaries = subsidiaries.annotate(Count("mission__timesheet__consultant"))
        subsidiaries = subsidiaries.filter(mission__timesheet__consultant__count__gt=0)

    for subsidiary in subsidiaries:
        consultants_count[subsidiary] = []
        subcontractors_count[subsidiary] = []

    month = start_date
    while month < end_date:
        next_month = nextMonth(month)
        iso_months.append(month.isoformat())
        for subsidiary in subsidiaries:
            consultants_count[subsidiary].append(consultants.filter(company=subsidiary,
                                                                    timesheet__mission__nature__in=("PROD", "NONPROD"),
                                                                    timesheet__working_date__gte=month,
                                                                    timesheet__working_date__lt=next_month).distinct().count())
            subcontractors_count[subsidiary].append(subcontractors.filter(timesheet__working_date__gte=month,
                                                                          timesheet__working_date__lt=next_month,
                                                                          timesheet__mission__subsidiary=subsidiary,
                                                                          timesheet__mission__nature="PROD").distinct().count())

        month = next_month

    if not iso_months or set(consultants_count) == {None}:
        return HttpResponse('')

    graph_data.append(["x"] + iso_months)
    for subsidiary in subsidiaries:
        graph_data.append([_("consultants %s" % subsidiary)] + consultants_count[subsidiary])
        graph_data.append([_("subcontractors %s" % subsidiary)] + subcontractors_count[subsidiary])

    return render(request, "people/graph_people_count.html",
                  {"graph_data": json.dumps(graph_data),
                   "series_colors": COLORS,
                   "subsidiaries": subsidiaries,
                   "user": request.user})
