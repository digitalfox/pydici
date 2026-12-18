"""
Helper module to persist django-filter FilterSet values or plain URL filter param in the user's Django session.

Usage with django-filter:

    pf = PersistentFilters(request)
    filter = MissionFilter(pf.filter_data(MissionFilter), queryset=Mission.objects.all(), request=request)

Usage with plain URL parameter:
    pf = PersistentFilters(request)
    projection = pf.param("projection", "balanced", ("none", "balanced", "full"))

Author: Sébastien Renard (sebastien.renard@digitalfox.org)
License: AGPL v3 or newer
"""

from django.http import QueryDict
from django_filters import FilterSet

# Session key holding the persistent filter state of the user
SESSION_KEY = "persistent_filters"

# Sub-key, under a page's state, for the plain URL parameters (not FilterSet fields)
PARAMS_KEY = "__params__"


class PersistentFilters:
    """Persists django-filter FilterSet values in the user's Django session."""

    def __init__(self, request, page=None):
        self.request = request
        self.page = page if page is not None else self._current_page()

    def _current_page(self):
        """The current page is the URL route, e.g. "staffing:holidays_planning"."""
        match = getattr(self.request, "resolver_match", None)
        if match is not None:
            if match.view_name:
                return match.view_name
            func = getattr(match, "func", None)
            if func is not None:
                return f"{func.__module__}.{func.__qualname__}"
        return "default"

    def filter_data(self, filter_class):
        """Return the data to pass to a FilterSet, and persist it in the session.
        Merges the values stored in the user session with the request.GET
        values (request.GET wins, even when empty, so that submitting the
        filter form with an empty field clears this field). Only the fields
        declared by the FilterSet are considered, so the other URL parameters
        (page, month, DataTables parameters, submit, ...) are neither passed
        to the filter nor stored in the session.
        """
        if not issubclass(filter_class, FilterSet):
            raise TypeError("filter_data only handles django-filter FilterSet classes")
        stored = self._stored(filter_class)
        data = QueryDict(mutable=True)
        for name in filter_class.get_filters():
            if name in self.request.GET:
                # request.GET wins over the session, empty values included
                values = self.request.GET.getlist(name)
            else:
                values = stored.get(name)
                if isinstance(values, str):
                    values = [values]
                values = [value for value in (values or []) if value]
            for value in values:
                data.appendlist(name, value)
        self._persist(filter_class, data)
        return data

    def param(self, name, default, choices):
        """Return the effective value of a plain URL parameter, and persist it in the session.

        For page options that are not fields of a FilterSet (e.g. "groupby"):
        a valid request.GET value wins over the value stored in the session,
        an invalid or missing parameter falls back to the stored value, then
        to default. The effective value is stored in the session (per page,
        under PARAMS_KEY), except when it is the default, so the option
        survives URL reloads (e.g. changing the month).
        """
        valid = set(choices)
        stored = self._stored_params().get(name)
        value = self.request.GET.get(name)
        if value not in valid:
            value = stored if stored in valid else default
        self._persist_param(name, None if value == default else value)
        return value

    def _stored(self, filter_class):
        """The filter values stored in the session for the current page."""
        page_filters = self.request.session.get(SESSION_KEY, {}).get(self.page, {})
        return page_filters.get(filter_class.__name__, {})

    def _stored_params(self):
        """The plain URL parameter values stored in the session for the current page."""
        page_filters = self.request.session.get(SESSION_KEY, {}).get(self.page, {})
        return page_filters.get(PARAMS_KEY, {})

    def _persist(self, filter_class, data):
        """Store the effective filter values in the session (non-empty only)."""
        stored = {}
        for name in data:
            values = [value for value in data.getlist(name) if value]
            if values:
                stored[name] = values[0] if len(values) == 1 else values
        filters = dict(self.request.session.get(SESSION_KEY, {}))
        page_filters = dict(filters.get(self.page, {}))
        if stored:
            page_filters[filter_class.__name__] = stored
        else:
            page_filters.pop(filter_class.__name__, None)
        if page_filters:
            filters[self.page] = page_filters
        else:
            filters.pop(self.page, None)
        # Only touch the session if the state actually changed
        if filters != self.request.session.get(SESSION_KEY):
            if filters:
                self.request.session[SESSION_KEY] = filters
            elif SESSION_KEY in self.request.session:
                del self.request.session[SESSION_KEY]

    def _persist_param(self, name, value):
        """Store a plain parameter value in the session (None removes it)."""
        params = dict(self._stored_params())
        if params.get(name) == value:
            return  # Only touch the session if the state actually changed
        if value is None:
            params.pop(name, None)
        else:
            params[name] = value
        filters = dict(self.request.session.get(SESSION_KEY, {}))
        page_filters = dict(filters.get(self.page, {}))
        if params:
            page_filters[PARAMS_KEY] = params
        else:
            page_filters.pop(PARAMS_KEY, None)
        if page_filters:
            filters[self.page] = page_filters
        else:
            filters.pop(self.page, None)
        # Only touch the session if the state actually changed
        if filters != self.request.session.get(SESSION_KEY):
            if filters:
                self.request.session[SESSION_KEY] = filters
            elif SESSION_KEY in self.request.session:
                del self.request.session[SESSION_KEY]
