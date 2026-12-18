from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .auth import IsOwner, acting_role
from .models import User


def me(request):
    user = request.user
    return {
        "id": user.id,
        "name": user.name,
        "username": user.username,
        "role": user.role,
        "acting_role": acting_role(request),
    }


def check_password(password, user=None):
    try:
        validate_password(password or "", user)
    except DjangoValidationError as error:
        raise ValidationError({"password": " ".join(error.messages)})


class Session(APIView):
    """GET: who is signed in. POST: sign in. DELETE: sign out."""

    throttle_scope = "login"

    def get_permissions(self):
        return [AllowAny()] if self.request.method in ("GET", "POST") else super().get_permissions()

    def get_throttles(self):
        from rest_framework.throttling import ScopedRateThrottle

        return [ScopedRateThrottle()] if self.request.method == "POST" else []

    def get(self, request):
        get_token(request)  # sets the CSRF cookie for the sign-in form
        return Response({"user": me(request) if request.user.is_authenticated else None})

    def post(self, request):
        username = str(request.data.get("username", "")).strip().lower()
        user = authenticate(request, username=username, password=str(request.data.get("password", "")))
        if user is None:
            raise ValidationError({"detail": "The user name or password is not right."})
        login(request, user)
        request.user = user
        return Response({"user": me(request)})

    def delete(self, request):
        logout(request)
        return Response(status=204)


class Password(APIView):
    def post(self, request):
        user = request.user
        if not user.check_password(str(request.data.get("current", ""))):
            raise ValidationError({"current": "The current password is not right."})
        check_password(request.data.get("password"), user)
        user.set_password(request.data["password"])
        user.save(update_fields=["password"])
        update_session_auth_hash(request, user)
        return Response(status=204)


def person(user):
    return {
        "id": user.id,
        "name": user.name,
        "username": user.username,
        "role": user.role,
        "is_active": user.is_active,
        "last_login": user.last_login,
    }


class Team(APIView):
    """Names for the 'Follow-up by' list. Everyone signed in may read it."""

    def get(self, request):
        people = User.objects.filter(is_active=True).order_by("role", "name")
        return Response([{"id": u.id, "name": u.name, "role": u.role} for u in people])


class People(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        return Response([person(u) for u in User.objects.order_by("-is_active", "-role", "name")])

    def post(self, request):
        name = str(request.data.get("name", "")).strip()[:80]
        username = str(request.data.get("username", "")).strip().lower()[:150]
        role = request.data.get("role", User.MANAGER)
        if not name:
            raise ValidationError({"name": "Enter a name."})
        if not username or " " in username:
            raise ValidationError({"username": "Enter a user name without spaces, for example an email or mobile number."})
        if role not in dict(User.ROLES):
            raise ValidationError({"role": "Pick owner or manager."})
        if User.objects.filter(username=username).exists():
            raise ValidationError({"username": "Someone already uses this user name."})
        check_password(request.data.get("password"))
        user = User.objects.create_user(username=username, password=request.data["password"], name=name, role=role)
        return Response(person(user), status=201)


class Person(APIView):
    permission_classes = [IsOwner]

    @transaction.atomic
    def patch(self, request, pk):
        user = get_object_or_404(User.objects.select_for_update(), pk=pk)
        data = request.data
        if "name" in data:
            user.name = str(data["name"]).strip()[:80] or user.name
        if "role" in data:
            if data["role"] not in dict(User.ROLES):
                raise ValidationError({"role": "Pick owner or manager."})
            user.role = data["role"]
        if "is_active" in data:
            user.is_active = bool(data["is_active"])
        if data.get("password"):
            check_password(data["password"], user)
            user.set_password(data["password"])
        user.save()
        if not User.objects.filter(role=User.OWNER, is_active=True).exists():
            raise ValidationError({"detail": "At least one active owner is needed."})
        if user.pk == request.user.pk and data.get("password"):
            update_session_auth_hash(request, user)
        return Response(person(user))
