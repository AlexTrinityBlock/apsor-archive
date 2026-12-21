"""Pure Google Contacts rules: the fields read and the person bodies written.

The People API ``Person`` carries far more than the agent needs. Reads ask
for ``PERSON_FIELDS`` only, and writes touch the same small set: the name
(given and family), email addresses, phone numbers, the organization's name,
and the notes (the ``biographies`` field). An update changes only the fields
it names; its ``updatePersonFields`` mask lists exactly those, and the name
and organization keep the parts the update does not set.
"""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

# The fields every read asks for, and the only ones a write may set.
PERSON_FIELDS = "names,emailAddresses,phoneNumbers,organizations,biographies"
NOTES_MAX_CHARS = 2_000


@dataclass(frozen=True)
class ContactFields:
    """The values a create sets or an update changes; ``None`` means not given."""

    given_name: str | None = None
    family_name: str | None = None
    emails: Sequence[str] | None = None
    phones: Sequence[str] | None = None
    organization: str | None = None
    notes: str | None = None

    def empty(self) -> bool:
        return all(
            value is None
            for value in (
                self.given_name,
                self.family_name,
                self.emails,
                self.phones,
                self.organization,
                self.notes,
            )
        )


def _first(person: Mapping[str, Any], field: str) -> Mapping[str, Any]:
    """The primary entry of a repeated field, else the first one, else empty."""
    items = [item for item in person.get(field) or [] if isinstance(item, Mapping)]
    for item in items:
        metadata = item.get("metadata")
        if isinstance(metadata, Mapping) and metadata.get("primary"):
            return item
    return items[0] if items else {}


def _values(person: Mapping[str, Any], field: str) -> list[dict[str, str]]:
    return [
        {"value": str(item.get("value", "")), "type": str(item.get("type") or "")}
        for item in person.get(field) or []
        if isinstance(item, Mapping) and item.get("value")
    ]


def person_view(person: Mapping[str, Any]) -> dict[str, Any]:
    """The fields of a contact the agent and the approval card see."""
    name = _first(person, "names")
    organization = _first(person, "organizations")
    notes = str(_first(person, "biographies").get("value") or "")
    return {
        "resource_name": str(person.get("resourceName", "")),
        "display_name": str(name.get("displayName") or ""),
        "given_name": str(name.get("givenName") or ""),
        "family_name": str(name.get("familyName") or ""),
        "emails": _values(person, "emailAddresses"),
        "phones": _values(person, "phoneNumbers"),
        "organization": str(organization.get("name") or ""),
        "job_title": str(organization.get("title") or ""),
        "notes": notes[:NOTES_MAX_CHARS],
        "notes_truncated": len(notes) > NOTES_MAX_CHARS,
    }


def person_body(
    fields: ContactFields, current: Mapping[str, Any] | None = None
) -> tuple[dict[str, Any], list[str]]:
    """The ``Person`` body for the given fields, and its update mask.

    With ``current`` (an update), a name or organization change keeps the
    parts of the current primary entry it does not set; emails and phones
    replace the whole list.
    """
    body: dict[str, Any] = {}
    mask: list[str] = []
    if fields.given_name is not None or fields.family_name is not None:
        name = _first(current or {}, "names")
        given = fields.given_name if fields.given_name is not None else name.get("givenName")
        family = fields.family_name if fields.family_name is not None else name.get("familyName")
        entry = {
            key: str(value)
            for key, value in (("givenName", given), ("familyName", family))
            if value
        }
        body["names"] = [entry]
        mask.append("names")
    if fields.emails is not None:
        body["emailAddresses"] = [{"value": value} for value in fields.emails]
        mask.append("emailAddresses")
    if fields.phones is not None:
        body["phoneNumbers"] = [{"value": value} for value in fields.phones]
        mask.append("phoneNumbers")
    if fields.organization is not None:
        organization = _first(current or {}, "organizations")
        entry = {
            key: str(organization[key]) for key in ("title", "department") if organization.get(key)
        }
        body["organizations"] = [{"name": fields.organization, **entry}]
        mask.append("organizations")
    if fields.notes is not None:
        body["biographies"] = [{"value": fields.notes, "contentType": "TEXT_PLAIN"}]
        mask.append("biographies")
    return body, mask


__all__ = [
    "NOTES_MAX_CHARS",
    "PERSON_FIELDS",
    "ContactFields",
    "person_body",
    "person_view",
]
