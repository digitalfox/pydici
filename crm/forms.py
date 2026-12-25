# coding:utf-8
"""
CRM form setup
@author: Sébastien Renard <Sebastien.Renard@digitalfox.org>
@license: AGPL v3 or newer (http://www.gnu.org/licenses/agpl-3.0.html)
"""

import emoji

from django.utils.translation import gettext_lazy as _
from django.utils.translation import  gettext
from django.utils.encoding import smart_str
from django.urls import reverse
from django.forms.widgets import Textarea
from django.core.exceptions import ValidationError

from django_select2.forms import ModelSelect2Widget, ModelSelect2MultipleWidget
from crispy_forms.layout import Layout, Div, Column, Fieldset, HTML, Field, Row
from crispy_forms.bootstrap import FieldWithButtons, Tab, TabHolder

from crm.models import Client, BusinessBroker, Supplier, MissionContact, ClientOrganisation, Contact, Company, \
    AdministrativeContact
from people.forms import ConsultantChoices, ConsultantMChoices
from core.utils import capitalize
from core.forms import PydiciCrispyModelForm, PydiciSelect2WidgetMixin


def get_address_column(show_banner=True):
    if show_banner:
        banner = HTML(_("<em>Leave address blank to use company address</em>"))
    else:
        banner = None
    col = Column(banner,
                 TabHolder(Tab(_("Main address"), "street",
                               Div(Column("city", css_class="col-md-6"), Column("zipcode", css_class="col-md-6"),
                                   css_class="row"),
                               "country"),
                           Tab(_("Billing address"), "billing_street",
                               Div(Column("billing_city", css_class="col-md-6"),
                                   Column("billing_zipcode", css_class="col-md-6"), css_class="row"),
                               "billing_country"), ),
                 css_class="col-md-6")
    return col


class ClientChoices(PydiciSelect2WidgetMixin, ModelSelect2Widget):
    model = Client
    search_fields = ["organisation__name__icontains", "organisation__company__name__icontains",
                     "contact__name__icontains"]

    def get_queryset(self):
        return Client.objects.order_by("-active")

    def label_from_instance(self, obj):
        if obj.active:
            return smart_str(str(obj))
        else:
            return smart_str( gettext("%s (inactive)" % obj))


class ThirdPartyChoices(PydiciSelect2WidgetMixin, ModelSelect2Widget):
    """Common field for all models based on couple (company, contact)"""
    search_fields = ["contact__name__icontains", "company__name__icontains"]


class BusinessBrokerChoices(ThirdPartyChoices):
    model = BusinessBroker


class SupplierChoices(ThirdPartyChoices):
    model = Supplier


class MissionContactChoices(ThirdPartyChoices):
    model = MissionContact


class MissionContactMChoices(PydiciSelect2WidgetMixin, ModelSelect2MultipleWidget):
    model = MissionContact
    search_fields = ThirdPartyChoices.search_fields


class ContactChoices(PydiciSelect2WidgetMixin, ModelSelect2Widget):
    model = Contact
    search_fields = ["name__icontains", "email__icontains", "function__icontains",
                     "client__organisation__company__name__icontains",
                     "client__organisation__name__icontains"]


class ContactMChoices(PydiciSelect2WidgetMixin, ModelSelect2MultipleWidget):
    model = Contact
    search_fields = ["name__icontains", "email__icontains", "function__icontains",
                     "client__organisation__company__name__icontains",
                     "client__organisation__name__icontains"]


class BillingContactChoice(PydiciSelect2WidgetMixin, ModelSelect2Widget):
    model = AdministrativeContact
    search_fields = ["contact__name__icontains", "contact__email__icontains", "function__name__icontains",
                     "company__name__icontains"]


class ClientOrganisationChoices(PydiciSelect2WidgetMixin, ModelSelect2Widget):
    model = ClientOrganisation
    search_fields = ["name__icontains", "company__name__icontains", "company__code__icontains"]


class CompanyChoices(PydiciSelect2WidgetMixin, ModelSelect2Widget):
    model = Company
    search_fields = ["name__icontains", "code__icontains"]


class ClientForm(PydiciCrispyModelForm):
    class Meta:
        model = Client
        fields = "__all__"
        widgets = {"contact": ContactChoices,
                   "organisation": ClientOrganisationChoices,
                   "billing_contact": BillingContactChoice}

    def __init__(self, *args, **kwargs):
        super(ClientForm, self).__init__(*args, **kwargs)
        self.helper.layout = Layout(Div(
            Column(
                FieldWithButtons(
                    "organisation",
                    HTML(
                        "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                            "crm:client_organisation"))),
                FieldWithButtons("contact",
                                 HTML(
                                     "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                                         "crm:contact_create"))),
                css_class="col-md-6"),
            Column(
                "expectations", "alignment",
                css_class="col-md-6"),
            css_class="row my-2"),
            "active",
            self.submit)
        self.inline_helper.layout = Layout(
            Div(Column(FieldWithButtons("organisation",
                                        HTML(
                                            """<a role='button' class='btn btn-primary' href='#' onclick='$("#organisationForm").show("slow"); $("#organisation_input_group").hide("slow")'><i class='bi bi-plus'></i></a>"""),
                                        css_id="organisation_input_group"),
                       FieldWithButtons("contact",
                                        HTML(
                                            """<a role='button' class='btn btn-primary' href='#' onclick='$("#contactForm").show("slow"); $("#contact_input_group").hide("slow")'><i class='bi bi-plus'></i></a>"""),
                                        css_id="contact_input_group"),
                       css_class="col-md-6"),
                Column("alignment",
                       "expectations",
                       css_class="col-md-6"),
                css_class="row"))


class ClientOrganisationForm(PydiciCrispyModelForm):
    class Meta:
        model = ClientOrganisation
        fields = "__all__"
        widgets = {"company": CompanyChoices}

    def __init__(self, *args, **kwargs):
        super(ClientOrganisationForm, self).__init__(*args, **kwargs)
        self.helper.layout = Layout(Div(Column("name", FieldWithButtons("company",
                                                                        HTML("""<a role='button' class='btn btn-primary' href='%s' target='_blank'>
                                                                                <i class='bi bi-plus'></i></a>""" % reverse("crm:company"))),
                                               "business_sector",
                                               Field("vat_id", placeholder=_("Leave blank to use company vat id")),
                                               Field("legal_id", placeholder=_("Leave blank to use company legal id")),
                                               Field("billing_id", placeholder=_("Leave blank to use company billing id")),
                                               "billing_lang",
                                               "billing_name",
                                               FieldWithButtons(
                                                   "billing_contact",
                                                   HTML(
                                                       "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                                                           "crm:administrative_contact_add"))),
                                               css_class="col-md-6"),
                                        get_address_column(),
                                        css_class="row my-2"),
                                    self.submit)
        self.inline_helper.layout = Layout(Fieldset(_("Client organisation"),
                                                    Row(Column("name",
                                                               Field("billing_name", placeholder=_("Leave blank to use standard name")),
                                                               FieldWithButtons("company", HTML(
                                                                   """<a role='button' class='btn btn-primary' href='#' onclick='$("#companyForm").show("slow"); $("#company_input_group").hide("slow")'><i class='bi bi-plus'></i></a>"""),
                                                                                css_id="company_input_group")),
                                                        Column("business_sector", "billing_lang"),
                                                        Column(Field("vat_id", placeholder=_("Leave blank to use company vat id")),
                                                               Field("legal_id", placeholder=_("Leave blank to use company legal id")),
                                                               Field("billing_id", placeholder=_("Leave blank to use company billing id"))),
                                                        ),
                                                    css_id="organisationForm"))


class CompanyForm(PydiciCrispyModelForm):
    class Meta:
        model = Company
        exclude = ["external_id", ]
        widgets = {"businessOwner": ConsultantChoices,
                   "billing_street": Textarea(attrs={'cols': 17, 'rows': 2}),
                   "street": Textarea(attrs={'cols': 17, 'rows': 2}),
                   "legal_description": Textarea(attrs={'cols': 17, 'rows': 2})}

    def __init__(self, *args, **kwargs):
        css_id = kwargs.pop("css_id", "companyForm")
        super(CompanyForm, self).__init__(*args, **kwargs)
        self.helper.layout = Layout(
            Div(Column("name", "code", "businessOwner", "business_sector", "vat_id", "legal_id", "billing_id", "web", "legal_description", css_class="col-md-6"),
                get_address_column(show_banner=False), css_class="row my-2"),
            self.submit)
        self.inline_helper.layout = Layout(Fieldset(_("Company"),
                                                    Row(Column("name", "businessOwner", "business_sector"),
                                                        Column("code", "web"),
                                                        Column("vat_id", "legal_id", "billing_id")),
                                                    css_id=css_id))

    def clean_name(self):
        if emoji.emoji_count(self.cleaned_data["name"]):
            raise ValidationError(_("Name cannot contain emojis"))
        return self.cleaned_data["name"]

    def clean_code(self):
        if emoji.emoji_count(self.cleaned_data["code"]):
            raise ValidationError(_("Code cannot contain emojis"))
        return self.cleaned_data["code"].upper()


class ContactForm(PydiciCrispyModelForm):
    class Meta:
        model = Contact
        exclude = ["external_id", ]
        widgets = {"contact_points": ConsultantMChoices}

    def __init__(self, *args, **kwargs):
        css_id = kwargs.pop("css_id", "contactForm")
        super(ContactForm, self).__init__(*args, **kwargs)
        self.helper.layout = Layout(Div(Column("name", "email", "function", "contact_points", css_class="col-md-6"),
                                        Column("mobile_phone", "phone", css_class="col-md-6"),
                                        css_class="row"),
                                    self.submit)
        self.inline_helper.layout = Layout(Fieldset(_("Contact"),
                                                    Row(Column("name"), Column("mobile_phone")),
                                                    Row(Column("email"), Column("phone")),
                                                    Row(Column("function")),
                                                    Row("contact_points", css_class="col-md-6"),
                                                    css_id=css_id),
                                           )

    def clean_name(self):
        return capitalize(self.cleaned_data["name"])


class MissionContactForm(PydiciCrispyModelForm):
    class Meta:
        model = MissionContact
        fields = "__all__"
        widgets = {"contact": ContactChoices,
                   "company": CompanyChoices}

    def __init__(self, *args, **kwargs):
        mission_id = kwargs.pop("mission_id", None)
        super(MissionContactForm, self).__init__(*args, **kwargs)
        if mission_id:
            self.inline_helper.form_action = reverse("crm:linked_mission_contact_create", args=[mission_id])
        self.inline_helper.layout = Layout(Div(
            Column(FieldWithButtons("contact",
                                    HTML("""<a role='button' class='btn btn-primary' href='#' onclick='$("#contactForm").show("slow"); $("#contact_input_group").hide("slow")'><i class='bi bi-plus'></i></a>"""),
                                    css_id="contact_input_group"),
                   css_class="col-md-6"),
            Column(FieldWithButtons("company",
                                    HTML("""<a role='button' class='btn btn-primary' href='#' onclick='$("#companyForm").show("slow"); $("#company_input_group").hide("slow")'><i class='bi bi-plus'></i></a>"""),
                                    css_id="company_input_group"),
                   css_class="col-md-6"),
            css_class="row"))


class BusinessBrokerForm(PydiciCrispyModelForm):
    class Meta:
        model = BusinessBroker
        fields = "__all__"
        widgets = {"contact": ContactChoices,
                   "company": CompanyChoices}

    def __init__(self, *args, **kwargs):
        super(BusinessBrokerForm, self).__init__(*args, **kwargs)
        self.helper.layout = Layout(Div(Column(FieldWithButtons("contact", HTML(
            "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                "crm:contact_create"))),
                                               "billing_name",
                                               css_class="col-md-6"),
                                        Column(FieldWithButtons("company", HTML(
                                            "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                                                "crm:company"))),
                                               css_class="col-md-6"),
                                        css_class="row"),
                                    self.submit)
        self.inline_helper.layout = Layout(Fieldset(_("Business broker"),
                                                    Row(Column(
                                                        FieldWithButtons("contact",HTML(
                                                                """<a role='button' class='btn btn-primary' href='#' onclick='$("#brokerContactForm").show("slow"); $("#broker_contact_input_group").hide("slow")'><i class='bi bi-plus'></i></a>"""),
                                                                css_id="broker_contact_input_group")),
                                                        Column(
                                                            FieldWithButtons("company", HTML(
                                                                """<a role='button' class='btn btn-primary' href='#' onclick='$("#brokerCompanyForm").show("slow"); $("#broker_company_input_group").hide("slow")'><i class='bi bi-plus'></i></a>"""),
                                                                css_id="broker_company_input_group"))),
                                                    Row(Column("billing_name")),
                                                    css_id="businessbrokerForm"),
                                           )


class AdministrativeContactForm(PydiciCrispyModelForm):
    class Meta:
        model = AdministrativeContact
        fields = "__all__"
        widgets = {"contact": ContactChoices,
                   "company": CompanyChoices}

    def __init__(self, *args, **kwargs):
        super(AdministrativeContactForm, self).__init__(*args, **kwargs)
        self.helper.layout = Layout(Div(Column("function", "default_phone", "default_mail",
                                               css_class="col-md-6"),
                                        Column(FieldWithButtons("company", HTML(
                                            "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                                                "crm:company"))),
                                               FieldWithButtons("contact", HTML(
                                                   "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                                                       "crm:contact_create"))),
                                               css_class="col-md-6"),
                                        css_class="row"),
                                    self.submit)


class SupplierForm(PydiciCrispyModelForm):
    class Meta:
        model = Supplier
        fields = "__all__"
        widgets = {"contact": ContactChoices,
                   "company": CompanyChoices}

    def __init__(self, *args, **kwargs):
        super(SupplierForm, self).__init__(*args, **kwargs)
        self.helper.layout = Layout(Div(Column(FieldWithButtons("contact", HTML(
            "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                "crm:contact_create"))),
                                               css_class="col-md-6"),
                                        Column(FieldWithButtons("company", HTML(
                                            "<a role='button' class='btn btn-primary' href='%s' target='_blank'><i class='bi bi-plus'></i></a>" % reverse(
                                                "crm:company"))),
                                               css_class="col-md-6"),
                                        css_class="row"),
                                    self.submit)
