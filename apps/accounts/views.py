"""Thin views: parse input → call service/selector → render."""

from django.conf import settings
from django.contrib import messages
from django.contrib.auth import login, logout
from django.contrib.auth import views as auth_views
from django.contrib.auth.decorators import login_required
from django.contrib.auth.forms import SetPasswordForm
from django.http import Http404, HttpRequest, HttpResponse
from django.shortcuts import redirect, render
from django.urls import reverse, reverse_lazy
from django.utils.http import url_has_allowed_host_and_scheme
from django.views.decorators.http import require_POST

from apps.accounts import ratelimit, selectors, services
from apps.accounts.forms import AddressForm, LoginForm, PasswordResetRequestForm, RegisterForm
from apps.accounts.models import User


def _base_url(request: HttpRequest) -> str:
    return request.build_absolute_uri("/")


def _user(request: HttpRequest) -> User:
    # Only called from @login_required views, where request.user is a real User.
    assert isinstance(request.user, User)  # noqa: S101 — narrows the type for mypy
    return request.user


def _safe_next(request: HttpRequest) -> str | None:
    target = request.POST.get("next") or request.GET.get("next")
    if target and url_has_allowed_host_and_scheme(
        target, allowed_hosts={request.get_host()}, require_https=request.is_secure()
    ):
        return target
    return None


# --------------------------------------------------------------------------- register / verify


def register(request: HttpRequest) -> HttpResponse:
    if request.user.is_authenticated:
        return redirect("accounts:account")
    form = RegisterForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        try:
            user = services.register(
                email=form.cleaned_data["email"],
                password=form.cleaned_data["password"],
                base_url=_base_url(request),
            )
        except services.EmailTaken:
            form.add_error("email", "An account with this email already exists.")
        else:
            login(request, user, backend="django.contrib.auth.backends.ModelBackend")
            # No "remember me" was offered, so the session ends with the browser (ACC-3).
            request.session.set_expiry(0)
            messages.success(
                request, "Account created. We've emailed you a link to verify your address."
            )
            return redirect("accounts:account")
    return render(request, "accounts/register.html", {"form": form})


def verify_email(request: HttpRequest, token: str) -> HttpResponse:
    try:
        services.verify_email(token=token)
    except services.InvalidVerificationLink:
        return render(request, "accounts/verify_invalid.html", status=400)
    messages.success(request, "Your email is verified. You can now place orders.")
    return redirect("accounts:account" if request.user.is_authenticated else "accounts:login")


@login_required
@require_POST
def resend_verification(request: HttpRequest) -> HttpResponse:
    user = _user(request)
    if user.email_verified:
        messages.info(request, "Your email is already verified.")
    else:
        try:
            services.resend_verification(
                user=user, base_url=_base_url(request), ip=ratelimit.client_ip(request)
            )
        except services.EmailRateLimited:
            messages.error(
                request,
                "We've already sent several links in the last hour. Please check your inbox"
                " (and spam folder), or try again later.",
            )
        else:
            messages.success(request, f"We've sent a new verification link to {user.email}.")
    return redirect("accounts:account")


# --------------------------------------------------------------------------- login / logout


def login_view(request: HttpRequest) -> HttpResponse:
    form = LoginForm(request.POST or None)
    status = 200
    if request.method == "POST" and form.is_valid():
        try:
            user = services.authenticate_with_limits(
                request=request,
                email=form.cleaned_data["email"],
                password=form.cleaned_data["password"],
            )
        except services.LoginRateLimited:
            form.add_error(None, "Too many login attempts. Please wait a few minutes, then retry.")
            status = 429
        except services.InvalidCredentials:
            form.add_error(None, "Email or password is incorrect.")
        else:
            login(request, user)
            # ACC-3: without "remember me" the cookie dies with the browser; with it, the
            # session lasts SESSION_COOKIE_AGE (2 weeks).
            request.session.set_expiry(
                settings.SESSION_COOKIE_AGE if form.cleaned_data["remember_me"] else 0
            )
            return redirect(_safe_next(request) or settings.LOGIN_REDIRECT_URL)
    context = {"form": form, "next": _safe_next(request) or ""}
    return render(request, "accounts/login.html", context, status=status)


@require_POST
def logout_view(request: HttpRequest) -> HttpResponse:
    logout(request)
    messages.info(request, "You've been logged out.")
    return redirect(settings.LOGOUT_REDIRECT_URL)


@login_required
def account(request: HttpRequest) -> HttpResponse:
    return render(request, "accounts/account.html", {"account": _user(request)})


# --------------------------------------------------------------------------- password reset


def password_reset_request(request: HttpRequest) -> HttpResponse:
    form = PasswordResetRequestForm(request.POST or None)
    status = 200
    if request.method == "POST" and form.is_valid():
        try:
            services.request_password_reset_limited(
                email=form.cleaned_data["email"],
                base_url=_base_url(request),
                ip=ratelimit.client_ip(request),
            )
        except services.EmailRateLimited:
            form.add_error(None, "Too many reset requests. Please wait an hour, then try again.")
            status = 429
        else:
            # Same response whether or not the email has an account.
            return redirect("accounts:password_reset_sent")
    response = render(
        request, "accounts/password_reset_request.html", {"form": form}, status=status
    )
    if status == 429:
        response["Retry-After"] = str(ratelimit.HOUR)
    return response


def password_reset_sent(request: HttpRequest) -> HttpResponse:
    return render(request, "accounts/password_reset_sent.html")


class PasswordResetConfirmView(auth_views.PasswordResetConfirmView):
    """Django's view: checks the token, moves it out of the URL into the session, sets the
    password with the validators applied. Not logged in afterwards (post_reset_login=False)."""

    template_name = "accounts/password_reset_confirm.html"
    success_url = reverse_lazy("accounts:password_reset_complete")

    def form_valid(self, form: SetPasswordForm) -> HttpResponse:  # type: ignore[type-arg]
        response = super().form_valid(form)
        if isinstance(form.user, User):
            services.password_was_reset(user=form.user)
        return response


def password_reset_complete(request: HttpRequest) -> HttpResponse:
    return render(request, "accounts/password_reset_complete.html")


# --------------------------------------------------------------------------- address book


def _address_data(form: AddressForm) -> services.AddressData:
    d = form.cleaned_data
    return services.AddressData(
        name=d["name"],
        phone=d["phone"],
        address_line=d["address_line"],
        area=d["area"],
        district=d["district"],
    )


@login_required
def address_list(request: HttpRequest) -> HttpResponse:
    addresses = selectors.addresses_for(_user(request).pk)
    return render(request, "accounts/address_list.html", {"addresses": addresses})


@login_required
def address_create(request: HttpRequest) -> HttpResponse:
    form = AddressForm(request.POST or None)
    if request.method == "POST" and form.is_valid():
        services.add_address(
            user_id=_user(request).pk,
            data=_address_data(form),
            make_default=form.cleaned_data["make_default"],
        )
        messages.success(request, "Address added.")
        return redirect("accounts:address_list")
    return render(request, "accounts/address_form.html", {"form": form, "creating": True})


@login_required
def address_edit(request: HttpRequest, pk: int) -> HttpResponse:
    user_id = _user(request).pk
    address = selectors.address_for(user_id=user_id, address_id=pk)
    if address is None:
        raise Http404
    form = AddressForm(request.POST or None, initial=AddressForm.initial_for(address))
    if request.method == "POST" and form.is_valid():
        try:
            services.update_address(
                user_id=user_id,
                address_id=pk,
                data=_address_data(form),
                make_default=form.cleaned_data["make_default"],
            )
        except services.AddressNotFound as exc:  # deleted in another tab meanwhile
            raise Http404 from exc
        messages.success(request, "Address updated.")
        return redirect("accounts:address_list")
    return render(request, "accounts/address_form.html", {"form": form, "creating": False})


@login_required
@require_POST
def address_delete(request: HttpRequest, pk: int) -> HttpResponse:
    try:
        services.delete_address(user_id=_user(request).pk, address_id=pk)
    except services.AddressNotFound as exc:
        raise Http404 from exc
    messages.success(request, "Address deleted.")
    return redirect("accounts:address_list")


@login_required
@require_POST
def address_set_default(request: HttpRequest, pk: int) -> HttpResponse:
    try:
        services.set_default_address(user_id=_user(request).pk, address_id=pk)
    except services.AddressNotFound as exc:
        raise Http404 from exc
    messages.success(request, "Default address updated.")
    return redirect(reverse("accounts:address_list"))
