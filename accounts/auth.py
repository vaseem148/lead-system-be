"""Who is asking, and as which role."""
import hashlib

from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import BasePermission
from rest_framework.throttling import SimpleRateThrottle

from .models import Role


class SessionAuth(SessionAuthentication):
    """Session cookie + CSRF check. Says 401 (not 403) when nobody is signed in, so the app shows the sign-in page."""

    def authenticate_header(self, request):
        return "Session"


class LoginNameRate(SimpleRateThrottle):
    """A limit per user name. The limit per address is not enough: somebody can guess from many addresses."""

    scope = "login_name"

    def get_cache_key(self, request, view):
        name = str(request.data.get("username", "")).strip().lower()
        return "login-name:" + hashlib.sha256(name.encode()).hexdigest()


def acting_role(request):
    """The owner can look at the app as any role. The server then answers exactly as it would for that role."""
    if not hasattr(request, "_acting_role"):
        role = request.user.role
        wanted = request.headers.get("X-View-As", "")
        if role.is_owner and wanted.isdecimal() and len(wanted) < 10:
            role = Role.objects.filter(pk=int(wanted)).first() or role
        request._acting_role = role
    return request._acting_role


def may(key):
    """A permission class for one right, for example permission_classes = [may("export")]."""

    class Allowed(BasePermission):
        message = "Your role does not allow this."

        def has_permission(self, request, view):
            return bool(request.user and request.user.is_authenticated and acting_role(request).may(key))

    return Allowed


class IsOwner(BasePermission):
    message = "Only the owner can do this."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and acting_role(request).is_owner)
