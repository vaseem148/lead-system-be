"""Who is asking, and as which role."""
from rest_framework.authentication import SessionAuthentication
from rest_framework.permissions import BasePermission

from .models import User


class SessionAuth(SessionAuthentication):
    """Session cookie + CSRF check. Says 401 (not 403) when nobody is signed in, so the app shows the sign-in page."""

    def authenticate_header(self, request):
        return "Session"


def acting_role(request):
    """The owner can look at the app as a manager. The server then answers exactly as it would for a manager."""
    user = request.user
    if user.is_owner and request.headers.get("X-View-As") == User.MANAGER:
        return User.MANAGER
    return user.role


def acts_as_owner(request):
    return acting_role(request) == User.OWNER


class IsOwner(BasePermission):
    message = "Only the owner can do this."

    def has_permission(self, request, view):
        return bool(request.user and request.user.is_authenticated and acts_as_owner(request))
