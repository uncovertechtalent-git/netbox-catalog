"""Create the catalog schema in NetBox 4.4+ (idempotent). Run inside the NetBox container:

    manage.py nbshell -c "exec(open('/tmp/schema.py').read())"

Creates three choice sets, nine custom fields on ipam.service (group "Catalog") and the tag "catalog".
Re-runs create what is missing and change nothing that exists: to change a choice set or a field after
the first run, edit it in the NetBox UI.
Owners (NetBox's own Owner model) are created by hand or by your own script.
"""
from core.models import ObjectType
from extras.models import CustomField, CustomFieldChoiceSet, Tag
from ipam.models import Service

ot = ObjectType.objects.get_for_model(Service)


def choice_set(name, choices):
    obj, created = CustomFieldChoiceSet.objects.get_or_create(
        name=name, defaults={"extra_choices": choices, "description": "service catalog"})
    print("created" if created else "exists", "choice set", name)
    return obj


auth = choice_set("catalog-auth", [["authentik-forward-auth", "SSO forward-auth at the proxy"], ["authentik-oidc", "SSO login (OIDC)"],
                                   ["local-login", "Local login"], ["api-token", "API token"], ["none", "None"]])
tier = choice_set("catalog-tier", [["core", "Core"], ["standard", "Standard"], ["best-effort", "Best effort"]])
section = choice_set("catalog-portal-section", [["apps", "Apps"], ["dashboards", "Dashboards"],
                                                ["local-models", "Local models"], ["network", "Network"]])

FIELDS = [
    ("catalog_title", "text", None, "Display name on the portal and launcher", None),
    ("catalog_url", "url", None, "Where a person opens the service", None),
    ("catalog_auth", "select", auth, "How a person signs in", None),
    ("catalog_backup_marker", "text", None, "Path of the backup's LAST_OK marker, or none", None),
    ("catalog_health_url", "url", None, "URL the portal checks; any answer below 500 is up", None),
    ("catalog_monitoring", "text", None, "Prometheus probe or alert that watches it", None),
    ("catalog_tier", "select", tier, "core, standard, best-effort", None),
    ("catalog_portal_section", "select", section, "Portal card the row goes in", None),
    ("catalog_launcher", "boolean", None, "Show as a launcher tile", True),
]
for i, (name, ftype, cs, desc, default) in enumerate(FIELDS):
    cf, created = CustomField.objects.get_or_create(name=name, defaults=dict(
        type=ftype, choice_set=cs, description=desc, group_name="Catalog", weight=100 + i * 10, default=default))
    cf.object_types.add(ot)
    print("created" if created else "exists", "field", name)

_, created = Tag.objects.get_or_create(slug="catalog", defaults={
    "name": "catalog", "color": "2196f3",
    "description": "Service is in the catalog: generates a portal row and a launcher tile"})
print("created" if created else "exists", "tag catalog")
