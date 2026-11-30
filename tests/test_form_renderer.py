"""Phase 8: `{{ form }}` renders through templates/components/ (config.forms.SetuFormRenderer)."""

from django import forms

from config.styleguide import DemoForm


def _html(form: forms.Form) -> str:
    return str(form)


def test_every_field_has_a_visible_label_linked_to_its_input() -> None:
    html = _html(DemoForm())
    for name in ("name", "email", "phone", "district", "note", "remember"):
        assert f'<label class="field__label" for="id_{name}">' in html
        assert f'id="id_{name}"' in html


def test_required_fields_are_marked_and_optional_ones_are_not() -> None:
    form = DemoForm()
    assert 'Full name<span class="field__required" aria-hidden="true">*</span>' in _html(form)
    assert "Mobile number</label>" in _html(form)


def test_help_text_is_linked_with_aria_describedby() -> None:
    html = _html(DemoForm())
    assert 'id="id_name_helptext"' in html
    assert 'aria-describedby="id_name_helptext"' in html


def test_errors_are_shown_and_linked_and_input_is_kept() -> None:
    form = DemoForm(data={"name": "Rahim", "email": "not-an-email", "district": "dhaka"})
    assert not form.is_valid()
    html = _html(form)
    assert '<ul class="field__errors" id="id_email_error">' in html
    assert 'aria-invalid="true"' in html
    assert 'aria-describedby="id_email_error"' in html
    assert 'value="not-an-email"' in html  # what was typed stays


def test_checkbox_comes_before_its_label() -> None:
    html = _html(DemoForm())
    box = html.index('id="id_remember"')
    label = html.index('for="id_remember"')
    assert box < label
    assert "field--check" in html


def test_form_wide_errors_are_an_error_alert() -> None:
    class Login(forms.Form):
        email = forms.EmailField()

        def clean(self) -> dict[str, object]:
            raise forms.ValidationError("Please enter a correct email and password.")

    form = Login(data={"email": "a@example.com"})
    form.is_valid()
    html = _html(form)
    assert 'class="alert alert--error form-errors" role="alert"' in html
    assert "Please enter a correct email and password." in html
