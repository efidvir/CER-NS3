"""Global choices for the fault-localization algorithm."""


DEFAULT_LOCALIZATION_OPTIONS = {
    "distance_mode": "vpn_aware",
    "distance_alarm_source": "raw",
    "conflict_probability_assignment": "per_component",
    "candidate_scoring": "endpoint_union",
    "internal_alarm_filter": "distribution",
}

LOCALIZATION_OPTIONS = dict(DEFAULT_LOCALIZATION_OPTIONS)

_ALLOWED_VALUES = {
    "distance_mode": {"vpn_aware", "hop"},
    "distance_alarm_source": {"raw", "observed"},
    "conflict_probability_assignment": {"per_component", "per_distance_bin"},
    "candidate_scoring": {"endpoint_union", "component_sum"},
    "internal_alarm_filter": {"distribution", "none"},
}


def set_localization_options(**changes):
    """Validate and update the process-wide localization choices."""

    unknown = set(changes) - set(DEFAULT_LOCALIZATION_OPTIONS)
    if unknown:
        raise ValueError(
            "unknown localization options: " + ", ".join(sorted(unknown))
        )

    updated = dict(LOCALIZATION_OPTIONS)
    updated.update(changes)
    for name, value in updated.items():
        if value not in _ALLOWED_VALUES[name]:
            raise ValueError(
                "invalid "
                + name
                + ": "
                + str(value)
                + "; expected one of "
                + ", ".join(sorted(_ALLOWED_VALUES[name]))
            )

    LOCALIZATION_OPTIONS.clear()
    LOCALIZATION_OPTIONS.update(updated)
    return get_localization_options()


def get_localization_options():
    """Return a copy suitable for metadata or worker initialization."""

    return dict(LOCALIZATION_OPTIONS)


def reset_localization_options():
    """Restore the established core behavior."""

    LOCALIZATION_OPTIONS.clear()
    LOCALIZATION_OPTIONS.update(DEFAULT_LOCALIZATION_OPTIONS)
    return get_localization_options()
