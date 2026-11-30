"""Form rendering for the design system (Phase 8).

`{{ form }}` and `{{ form.<field>.as_field_group }}` render through templates/components/form.html
and components/field.html, so every form gets the same labels, help text, required marker and error
list without per-form markup. `TemplatesSetting` makes the form renderer use the project's TEMPLATES
setting (so it finds `templates/components/`); it needs `django.forms` in INSTALLED_APPS for
Django's own widget templates.
"""

from django.forms.renderers import TemplatesSetting


class SetuFormRenderer(TemplatesSetting):
    form_template_name = "components/form.html"
    field_template_name = "components/field.html"
