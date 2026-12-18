"""
Test cases
@author: Sébastien Renard (sebastien.renard@digitalfox.org)
@license: AGPL v3 or newer (http://www.gnu.org/licenses/agpl-3.0.html)
"""

# Python/Django test modules
from django.test import TestCase, SimpleTestCase, RequestFactory, override_settings
from django.contrib.auth.models import Group, User
from django.contrib.staticfiles.testing import StaticLiveServerTestCase
from django.conf import settings

# Selenium
from selenium import webdriver
from selenium.webdriver.chrome.service import Service as ChromiumService
from webdriver_manager.chrome import ChromeDriverManager
from webdriver_manager.core.os_manager import ChromeType
from selenium.webdriver.chrome.options import ChromiumOptions


# Pydici modules
from core.utils import monthWeekNumber, previousWeek, nextWeek, cumulateList, capitalize, get_parameter
from core.models import GroupFeature, FEATURES, Parameter

# Python modules used by tests
from datetime import date
import os
import os.path
import re


TEST_USERNAME = "sre"
PYDICI_PAGES = ("/",
                "/search",
                "/search?q=lala",
                "/leads/1/",
                "/leads/2/",
                "/leads/3/",
                "/admin/",
                "/leads/mail/html",
                "/leads/review",
                "/staffing/pdcreview/",
                "/staffing/pdc_optim/",
                "/staffing/pdcreview/2009/07",
                "/staffing/production-report/",
                "/staffing/production-report/2009/07",
                "/staffing/fixed-price-mission-report/",
                "/staffing/missions/",
                "/staffing/missions/all",
                "/staffing/mission/1/",
                "/staffing/mission/1/#tab-staffing",
                "/staffing/mission/1/#tab-timesheet",
                "/staffing/mission/2/",
                "/staffing/mission/2/#tab-staffing",
                "/staffing/mission/2/#tab-timesheet",
                "/staffing/mission/3/",
                "/staffing/mission/3/#tab-staffing",
                "/staffing/mission/3/#tab-timesheet",
                "/staffing/timesheet/global",
                "/staffing/timesheet/global/?csv",
                "/staffing/timesheet/global/2010/11",
                "/staffing/holidays_pivot_report/201001/201101",
                "/staffing/holidays_pivot_report/",
                "/staffing/holidays_report/",
                "/staffing/holidays_report/2010/04",
                "/staffing/holidays_report/2015/04",
                "/staffing/non-prod_report/201001/201101",
                "/staffing/non-prod_report/",
                "/staffing/graph/profile-rates/",
                "/staffing/graph/timesheet-rates/",
                "/staffing/mission/1/deactivate",
                "/people/home/consultant/1/",
                "/people/home/consultant/2/",
                "/people/home/consultant/3/",
                "/people/home/consultant/1/#tab-staffing",
                "/people/home/consultant/1/#tab-timesheet",
                "/people/home/consultant/1/#tab-achievements",
                "/crm/company/1/detail",
                "/crm/company/all",
                "/billing/graph/billing",
                "/billing/bill_review",
                "/billing/bill_delay",
                "/billing/bill/client/add",
                "/billing/bill/client/archive",
                "/billing/bill/supplier/add",
                "/billing/bill/supplier/archive",
                "/billing/bill/supplier/validation",
                "/risks",
                "/admin/",
                "/admin/crm/",
                "/admin/crm/client/",
                "/admin/crm/subsidiary/",
                "/admin/crm/company/",
                "/admin/crm/contact/",
                "/admin/crm/businessbroker/",
                "/admin/crm/supplier/",
                "/admin/crm/administrativefunction/",
                "/admin/crm/administrativecontact/",
                "/admin/crm/missioncontact/",
                "/admin/crm/clientorganisation/",
                "/admin/leads/",
                "/admin/leads/lead/",
                "/leads/activities",
                "/leads/activity",
                "/leads/activity/1/detail",
                "/leads/pivotable/activities",
                "/billing/bill/client/1/edit",
                "/billing/bill/client/1/detail",
                "/billing/bill/client/creation",
                "/billing/bill/supplier/1",
                "/billing/bill/internal/add",
                "/billing/bill/internal/1/edit",
                "/billing/bill/internal/1/detail",
                "/billing/bill/internal/creation",
                "/billing/bill/internal/archive",
                "/billing/pre_billing/",
                "/billing/pre_billing/mine/",
                "/crm/contact/add/",
                "/crm/contact/1/",
                "/crm/contact/all/",
                "/crm/businessbroker/add/",
                "/crm/businessbroker/1/update",
                "/crm/businessbroker/all/",
                "/crm/supplier/add/",
                "/crm/supplier/1/update",
                "/crm/supplier/all/",
                "/crm/clients/ranking",
                "/expense/",
                "/expense/1",
                "/expense/history/",
                "/expense/chargeable/",
                "/expense/payment/",
                "/people/tasks/consultants_tasks",
                "/tag/1/",
                "/tag/manage",
                )

PYDICI_NON_HTML_PAGES = ("/leads/csv/all",
                         "/leads/csv/active",
                         "/leads/mail/text",
                         "/staffing/timesheet/detailed/?",
                         "/staffing/timesheet/detailed/2010/11",
                         "/staffing/timesheet/detailed/2010/11?csv",
                         "/billing/bill/client/pdf/1",
                         "/billing/bill/client/html/1",
                         "/billing/bill/internal/pdf/1",
                         "/billing/bill/internal/html/1",
                         "/billing/bill/file/client/1",
                         "/leads/csv/leads",
                         "/leads/csv/active-leads",
)

PYDICI_AJAX_PAGES = (
                "/staffing/forecast/consultant/1/",
                "/staffing/timesheet/consultant/1/",
                "/staffing/forecast/consultant/1/",
                "/staffing/timesheet/consultant/1/?csv",
                "/staffing/timesheet/consultant/1/2010/10",
                "/staffing/timesheet/consultant/1/2010/10/week_2",
                "/staffing/timesheet/mission/1/",
                "/staffing/timesheet/mission/1/?csv",
                "/staffing/timesheet/mission/1/?pdf",
                "/staffing/timesheet/mission/1/?csv_grouped",
                "/staffing/forecast/mission/1/",
                "/staffing/missions/consultant/1/",
                "/staffing/missions/consultant/6/",
                "/staffing/mission/1/consultants",
                "/staffing/graph/rates/consultant/1",
                "/staffing/graph/timesheet-rates/",
                "/staffing/graph/profile-rates/",
                "/leads/graph/leads-bar",
                "/crm/company/graph/sales",
                "/crm/company/graph/sales/lastyear",
                "/crm/company/1/pivotable",
                "/billing/graph/yearly-billing",
                "/people/achievements/consultant/1/",
                "/people/detail/consultant/1/",
                "/people/profile/consultant/1/",
                "/people/graph/people-count/",
                "/leads/graph/leads-bar",
                "/leads/graph/won-rate",
                "/leads/graph/leads-pipe",
                "/leads/graph/leads-activity",
                "/leads/graph/activities-activity",
                "/billing/graph/billing",
                "/billing/graph/yearly-billing",
                "/billing/graph/outstanding-billing",
                "/crm/company/graph/sales",
                "/crm/company/graph/sales/lastyear",
                "/crm/company/1/graph/business_activity",
                "/crm/company/1/rates-margin",
                "/crm/company/1/billing",
)


PYDICI_FIXTURES = ["auth.json", "people.json", "crm.json",
                "leads.json", "staffing.json", "billing.json", "expense.json", "core.json"]


@override_settings(CELERY_TASK_ALWAYS_EAGER=True)
class SimpleTest(TestCase):
    fixtures = PYDICI_FIXTURES

    def setUp(self):
        setup_test_user_features()
        self.test_user = User.objects.get(username=TEST_USERNAME)

    def test_basic_page(self):
        self.client.force_login(self.test_user)
        error_msg = "Failed to test url %s (got %s instead of 200)"
        for page in PYDICI_PAGES+PYDICI_NON_HTML_PAGES:
            response = self.client.get(page)
            self.assertEqual(response.status_code, 200, error_msg % (page, response.status_code))
        for page in PYDICI_AJAX_PAGES:
            response = self.client.get(page, HTTP_X_REQUESTED_WITH="XMLHttpRequest")
            self.assertEqual(response.status_code, 200, error_msg % (page, response.status_code))

    def test_page_with_args(self):
        self.client.force_login(self.test_user)
        for page, args in (("/search", {"q": "a"}),
                           ("/search", {"q": "coucou"}),
                           ("/search", {"q": "a+e"})):
            response = self.client.get(page, args)
            self.assertEqual(response.status_code, 200,
                             "Failed to test url %s (got %s instead of 200)" % (page, response.status_code))

    def test_redirect(self):
        self.client.force_login(self.test_user)
        response = self.client.get("/help")
        self.assertEqual(response.status_code, 301)
        for page in ("/staffing/mission/newfromdeal/1/",
                     "/staffing/mission/newfromdeal/2/",
                     "/staffing/forecast/mission/1/",
                     "/staffing/forecast/mission/2/",
                     "/staffing/forecast/mission/3/",
                     "/staffing/timesheet/mission/1/",
                     "/staffing/timesheet/mission/2/",
                     "/staffing/timesheet/mission/3/",
                     "/people/detail/consultant/1/",
                     ):
            response = self.client.get(page)
            self.assertEqual(response.status_code, 302)

    def test_not_found_page(self):
        self.client.force_login(self.test_user)
        for page in ("/leads/234/",
                     "/staffing/mission/5435/"):
            response = self.client.get(page)
            self.assertEqual(response.status_code, 404,
                                 "Failed to test url %s (got %s instead of 404" % (page, response.status_code))

    def test_pdc_review(self):
        self.client.force_login(self.test_user)
        url = "/staffing/pdcreview/2009/07"
        for arg in ({}, {"projected": ""}, {"groupby": "manager"}, {"groupby": "position"},
                    {"n_month": "5"}, {"n_month": "50"}):
            response = self.client.get(url, arg)
            self.assertEqual(response.status_code, 200,
                "Failed to test pdc_review with arg %s (got %s instead of 200" % (arg, response.status_code))


class PersistentFiltersTest(SimpleTestCase):
    """django-filter FilterSet state is persisted in the user session, per page"""

    def _request(self, session, path, match):
        request = RequestFactory().get(path)
        request.session = session
        request.resolver_match = match
        return request

    def test_persistent_filters(self):
        from django.urls import reverse, resolve
        from core.persistent_filters import PersistentFilters, SESSION_KEY
        from people.filters import ConsultantFilter

        session = {}
        page = reverse("staffing:holidays_planning")
        match = resolve(page)
        self.assertEqual(match.view_name, "staffing:holidays_planning")

        # A submitted filter is stored in the session, the other URL parameters are ignored
        request = self._request(session, page + "?subcontractor=True&year=2025&month=06", match)
        data = PersistentFilters(request).filter_data(ConsultantFilter)
        self.assertEqual(data.get("subcontractor"), "True")
        self.assertNotIn("year", data)
        self.assertNotIn("month", data)
        self.assertEqual(session[SESSION_KEY]["staffing:holidays_planning"]["ConsultantFilter"], {"subcontractor": "True"})

        # On the next visit, the persisted value is applied
        request = self._request(session, page, match)
        data = PersistentFilters(request).filter_data(ConsultantFilter)
        self.assertEqual(data.get("subcontractor"), "True")

        # request.GET overrides the persisted value
        request = self._request(session, page + "?subcontractor=False", match)
        data = PersistentFilters(request).filter_data(ConsultantFilter)
        self.assertEqual(data.get("subcontractor"), "False")
        self.assertEqual(session[SESSION_KEY]["staffing:holidays_planning"]["ConsultantFilter"], {"subcontractor": "False"})

        # An empty value clears the persisted value (no value = no filter)
        request = self._request(session, page + "?subcontractor=", match)
        data = PersistentFilters(request).filter_data(ConsultantFilter)
        self.assertEqual(data.get("subcontractor"), "")
        self.assertNotIn(SESSION_KEY, session)

    def test_persistent_filters_multiple_values(self):
        from django.urls import reverse, resolve
        from core.persistent_filters import PersistentFilters, SESSION_KEY
        from people.filters import ConsultantFilter

        session = {}
        page = reverse("staffing:holidays_planning")
        match = resolve(page)

        # Multi-value filters are stored as a list and applied on the next visit
        request = self._request(session, page + "?profil=1&profil=2", match)
        data = PersistentFilters(request).filter_data(ConsultantFilter)
        self.assertEqual(data.getlist("profil"), ["1", "2"])
        self.assertEqual(session[SESSION_KEY]["staffing:holidays_planning"]["ConsultantFilter"], {"profil": ["1", "2"]})
        request = self._request(session, page, match)
        data = PersistentFilters(request).filter_data(ConsultantFilter)
        self.assertEqual(data.getlist("profil"), ["1", "2"])

    def test_persistent_filters_per_page(self):
        from django.urls import reverse, resolve
        from core.persistent_filters import PersistentFilters, SESSION_KEY
        from people.filters import ConsultantFilter

        session = {}
        # A filter on one page is not applied on another page
        match1 = resolve(reverse("staffing:holidays_planning"))
        match2 = resolve(reverse("staffing:prod_report"))
        request = self._request(session, reverse("staffing:holidays_planning") + "?subcontractor=True", match1)
        PersistentFilters(request).filter_data(ConsultantFilter)
        self.assertIn(SESSION_KEY, session)
        request = self._request(session, reverse("staffing:prod_report"), match2)
        data = PersistentFilters(request).filter_data(ConsultantFilter)
        self.assertEqual(data.get("subcontractor"), None)

    def test_persistent_filters_page_override(self):
        from django.urls import reverse, resolve
        from core.persistent_filters import PersistentFilters, SESSION_KEY
        from people.filters import ConsultantFilter

        session = {}
        # The index and year/month URLs of pdc_review are the same page
        match_index = resolve(reverse("staffing:pdcreview-index"))
        match_month = resolve(reverse("staffing:pdcreview", args=(2025, 6)))
        request = self._request(session, reverse("staffing:pdcreview", args=(2025, 6)) + "?subcontractor=True", match_month)
        PersistentFilters(request, page="pdcreview").filter_data(ConsultantFilter)
        self.assertEqual(session[SESSION_KEY]["pdcreview"]["ConsultantFilter"], {"subcontractor": "True"})
        request = self._request(session, reverse("staffing:pdcreview-index"), match_index)
        data = PersistentFilters(request, page="pdcreview").filter_data(ConsultantFilter)
        self.assertEqual(data.get("subcontractor"), "True")

    def test_persistent_filters_param(self):
        from django.urls import reverse, resolve
        from core.persistent_filters import PersistentFilters, SESSION_KEY, PARAMS_KEY

        session = {}
        # Plain URL parameters (not FilterSet fields) are persisted per page
        match = resolve(reverse("staffing:pdcreview", args=(2025, 6)))
        page = reverse("staffing:pdcreview", args=(2025, 6))
        request = self._request(session, page + "?groupby=level", match)
        self.assertEqual(PersistentFilters(request, page="pdcreview").param("groupby", "manager", ("manager", "level")), "level")
        self.assertEqual(session[SESSION_KEY]["pdcreview"][PARAMS_KEY], {"groupby": "level"})

        # On the next visit (another month of the same page), the persisted value is applied
        request = self._request(session, reverse("staffing:pdcreview", args=(2025, 7)), match)
        self.assertEqual(PersistentFilters(request, page="pdcreview").param("groupby", "manager", ("manager", "level")), "level")

        # An invalid value does not override the persisted value
        request = self._request(session, page + "?groupby=position", match)
        self.assertEqual(PersistentFilters(request, page="pdcreview").param("groupby", "manager", ("manager", "level")), "level")
        self.assertEqual(session[SESSION_KEY]["pdcreview"][PARAMS_KEY], {"groupby": "level"})

        # request.GET overrides the persisted value, the default value is not stored
        request = self._request(session, page + "?groupby=manager", match)
        self.assertEqual(PersistentFilters(request, page="pdcreview").param("groupby", "manager", ("manager", "level")), "manager")
        self.assertNotIn(SESSION_KEY, session)

        # Without a stored value, the default is used and the session stays clean
        request = self._request(session, page, match)
        self.assertEqual(PersistentFilters(request, page="pdcreview").param("groupby", "manager", ("manager", "level")), "manager")
        self.assertNotIn(SESSION_KEY, session)


class UtilsTest(TestCase):
    def test_monthWeekNumber(self):
        # Week number, date
        dates = ((1, date(2011, 4, 1)),
                 (1, date(2011, 4, 3)),
                 (2, date(2011, 4, 4)),
                 (2, date(2011, 4, 10)),
                 (5, date(2011, 4, 30)))
        for weekNum, weekDate in dates:
            self.assertEqual(weekNum, monthWeekNumber(weekDate))

    def test_previousWeek(self):
        # Previous week first day, week day
        dates = ((date(2011, 3, 28), date(2011, 4, 1)),
                 (date(2011, 3, 28), date(2011, 4, 2)),
                 (date(2011, 3, 28), date(2011, 4, 3)),
                 (date(2011, 4, 1), date(2011, 4, 4)),
                 (date(2011, 4, 1), date(2011, 4, 10)),
                 (date(2011, 4, 18), date(2011, 4, 30)),
                 (date(2010, 12, 27), date(2011, 1, 1)),
                 (date(2010, 12, 27), date(2011, 1, 2)),
                 (date(2011, 1, 1), date(2011, 1, 3)),
                 )
        for firstDay, weekDay in dates:
            self.assertEqual(firstDay, previousWeek(weekDay))

    def test_nextWeek(self):
        # Previous week first day, week day
        dates = ((date(2011, 4, 4), date(2011, 4, 1)),
                 (date(2011, 4, 4), date(2011, 4, 2)),
                 (date(2011, 4, 4), date(2011, 4, 3)),
                 (date(2011, 4, 11), date(2011, 4, 4)),
                 (date(2011, 4, 11), date(2011, 4, 10)),
                 (date(2011, 5, 1), date(2011, 4, 30)),
                 (date(2011, 5, 2), date(2011, 5, 1)),
                 (date(2011, 1, 1), date(2010, 12, 31)),
                 (date(2011, 1, 3), date(2011, 1, 1)),
                 (date(2011, 1, 3), date(2011, 1, 2)),
                 (date(2011, 1, 10), date(2011, 1, 3)),
                 )
        for firstDay, weekDay in dates:
            self.assertEqual(firstDay, nextWeek(weekDay))

    def test_cumulateList(self):
        self.assertListEqual(cumulateList([1, 2, 3]), [1, 3, 6])
        self.assertListEqual(cumulateList([]), [])
        self.assertListEqual(cumulateList([8]), [8])

    def test_capitalize(self):
        data = (("coucou", "Coucou"),
                ("état de l'art", "État De L'Art"),
                ("fusion du si", "Fusion Du Si"),
                ("cohérence du SI", "Cohérence Du SI"),
                ("test-and-learn", "Test-And-Learn"))
        for word, capitalizeddWord in data:
            self.assertEqual(capitalizeddWord, capitalize(word))


    def test_parameter(self):
        self.assertRaises(Exception, get_parameter, "foo")
        p = Parameter(key="testT", value="valueT", type="TEXT", desc="test")
        p.save()
        self.assertEqual(get_parameter(p.key), p.value)
        p = Parameter(key="testF", value=0.666, type="FLOAT", desc="test")
        p.save()
        self.assertEqual(get_parameter(p.key), p.value)
        p.value=0.777
        p.save()
        self.assertEqual(get_parameter(p.key), p.value)


class SeleniumTestCase(StaticLiveServerTestCase):
    """Parent class of Selenium based tests"""
    def setUp(self):
        options = ChromiumOptions()
        options.headless = True
        options.add_argument("--no-sandbox")
        options.add_argument("--disable-dev-shm-usage")
        options.add_argument("--headless")
        self.driver = webdriver.Chrome(
            service=ChromiumService(ChromeDriverManager(chrome_type=ChromeType.CHROMIUM).install()), options=options)

    def tearDown(self):
        self.driver.close()

class SimpleJsTest(SeleniumTestCase):
    """Test page through selenium to check that javascript stuff is going well"""
    serialized_rollback = True
    fixtures = PYDICI_FIXTURES

    def test_missing_resource_and_js_errors(self):
        setup_test_user_features()
        urls = [self.live_server_url + page for page in PYDICI_PAGES]
        self.test_user = User.objects.get(username=TEST_USERNAME)
        self.client.force_login(self.test_user)
        cookie_name = settings.SESSION_COOKIE_NAME
        self.driver.get(urls[0])  # Need to init driver on a domain before setting cookie
        self.driver.get_log("browser")  # pop error log
        self.driver.add_cookie({"name": cookie_name, "value": self.client.cookies[cookie_name].value})
        for url in urls:
            self.driver.get(url)
            for log in self.driver.get_log("browser"):
                if re.search(r"favicon.*404.*", log["message"]):
                    continue  # ignore favicon 404 errors
                self.assertNotEqual(log["level"], "SEVERE",
                                    f"JS error on {url}\nsource {log['source']}\n{log['message']}")
        # cleanup downloaded files
        for f in ("04.csv", "download.csv"):
            try:
                os.unlink(f)
            except FileNotFoundError:
                pass


def setup_test_user_features():
    admin_group = Group(name="admin")
    admin_group.save()
    for name in FEATURES:
        GroupFeature(feature=name, group=admin_group).save()

    test_user = User.objects.get(username=TEST_USERNAME)
    test_user.groups.add(admin_group)
    test_user.save()
