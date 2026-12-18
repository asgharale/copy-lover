from dataclasses import dataclass
from typing import Callable


def errors(e) -> str:
    return "؛ ".join(getattr(e, "messages", None) or [str(e)])


def snippet(text, n: int) -> str:
    text = (text or "").strip().replace("\n", " ")
    return text if len(text) <= n else text[:n].rstrip() + "…"


@dataclass
class Step:
    name: str
    prompt: str
    kind: str = "text"                 # text | choice | int | float | image
    choices: object = None             # [(value, label)] or callable(user, values, arg)
    optional: bool = False
    secret: bool = False               # the admin's message is deleted after it is read
    parse: Callable | None = None      # (value, user, values) -> value; raise ValueError(message)
    min: float | None = None
    max: float | None = None
    label: str = ""                    # button text when used as an edit step

    def options(self, user, values, arg) -> list[tuple[str, str]]:
        c = self.choices(user, values, arg) if callable(self.choices) else (self.choices or [])
        return [(str(v), l) for v, l in c]


class Section:
    """One manageable object type. Lists, detail pages, wizards, toggles and deletes are generic."""
    key = ""
    title = ""
    parent_section = None              # key of the parent section (e.g. keywords -> channels)
    parent_field = None
    page_size = 8
    creatable = True
    deletable = True
    create_steps: list = []
    edit_steps: dict = {}              # field -> Step
    toggles: dict = {}                 # field -> label
    actions: dict = {}                 # action -> button label
    children: list = []                # [(section_key, label)]

    def scope(self, user):             # EVERYTHING must be limited to the user's own rows
        raise NotImplementedError

    def queryset(self, user, arg=None):
        qs = self.scope(user)
        if self.parent_field and arg:
            qs = qs.filter(**{self.parent_field: arg})
        return qs

    def label(self, obj) -> str:
        return str(obj)

    def detail(self, obj) -> str:
        return str(obj)

    def create(self, user, values, arg):
        raise NotImplementedError

    def get_value(self, obj, field):
        return getattr(obj, field)

    def set_value(self, obj, field, value, ctx):
        setattr(obj, field, "" if value is None else value)
        obj.full_clean()
        obj.save()

    def run_action(self, ctx, obj, action) -> str:
        return ""

    def parent_id(self, obj):
        return getattr(obj, f"{self.parent_field}_id") if self.parent_field else None

    def list_filters(self, arg) -> list:
        return []

    def delete_warning(self, obj) -> str:
        return ""
