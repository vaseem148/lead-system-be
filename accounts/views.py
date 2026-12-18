from django.contrib.auth import authenticate, login, logout, update_session_auth_hash
from django.contrib.auth.password_validation import validate_password
from django.core.exceptions import ValidationError as DjangoValidationError
from django.db import transaction
from django.db.models import Count
from django.middleware.csrf import get_token
from django.shortcuts import get_object_or_404
from rest_framework.exceptions import ValidationError
from rest_framework.permissions import AllowAny
from rest_framework.response import Response
from rest_framework.views import APIView

from .auth import IsOwner, LoginNameRate, acting_role
from .models import KEYS, PERMISSIONS, Role, User


def short(role):
    return {"id": role.id, "name": role.name, "is_owner": role.is_owner}


def me(request):
    user, acting = request.user, acting_role(request)
    return {
        "id": user.id,
        "name": user.name,
        "username": user.username,
        "role": short(user.role),
        "acting": short(acting) | {"can": acting.rights, "sees": acting.sees},
        # The owner can look at the app as any of these.
        "roles": [short(role) for role in Role.objects.all()] if user.role.is_owner else [],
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

        return [ScopedRateThrottle(), LoginNameRate()] if self.request.method == "POST" else []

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
        "role": short(user.role),
        "is_active": user.is_active,
        "last_login": user.last_login,
    }


class Team(APIView):
    """Names for the 'Follow-up by' list. Everyone signed in may read it."""

    def get(self, request):
        people = User.objects.filter(is_active=True).select_related("role").order_by("role__is_owner", "name")
        return Response([{"id": u.id, "name": u.name, "role": u.role.name} for u in people])


def pick_role(value):
    role = Role.objects.filter(pk=value).first() if isinstance(value, int) else None
    if not role:
        raise ValidationError({"role": "Pick a role from the list."})
    return role


class People(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        return Response([person(u) for u in User.objects.select_related("role").order_by("-is_active", "-role__is_owner", "role__name", "name")])

    def post(self, request):
        name = str(request.data.get("name", "")).strip()[:80]
        username = str(request.data.get("username", "")).strip().lower()[:150]
        if not name:
            raise ValidationError({"name": "Enter a name."})
        if not username or " " in username:
            raise ValidationError({"username": "Enter a user name without spaces, for example an email or mobile number."})
        role = pick_role(request.data.get("role"))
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
            user.role = pick_role(data["role"])
        if "is_active" in data:
            user.is_active = bool(data["is_active"])
        if data.get("password"):
            check_password(data["password"], user)
            user.set_password(data["password"])
        user.save()
        if not User.objects.filter(role__is_owner=True, is_active=True).exists():
            raise ValidationError({"detail": "At least one active owner is needed."})
        if user.pk == request.user.pk and data.get("password"):
            update_session_auth_hash(request, user)
        return Response(person(user))


# Roles ---------------------------------------------------------------------------------------------------------------


def full(role):
    people = getattr(role, "people_count", None)
    return short(role) | {"can": role.rights, "sees": role.sees, "people": role.people.count() if people is None else people}


def fill_role(role, data):
    if "name" in data or not role.pk:
        role.name = " ".join(str(data.get("name", "")).split())[:40]
        if not role.name:
            raise ValidationError({"name": "Enter a name, for example Telecaller."})
        if Role.objects.filter(name__iexact=role.name).exclude(pk=role.pk).exists():
            raise ValidationError({"name": "There is already a role with this name."})
    if "sees" in data:
        if data["sees"] not in Role.Sees.values:
            raise ValidationError({"sees": "Pick which leads this role sees."})
        role.sees = data["sees"]
    if "can" in data:
        wanted = data["can"] if isinstance(data["can"], list) else []
        if any(key not in KEYS for key in wanted):
            raise ValidationError({"can": "This right does not exist."})
        needed = [p["needs"] for p in PERMISSIONS if p["key"] in wanted and p.get("needs")]
        role.can = [key for key in KEYS if key in wanted or key in needed]
    role.save()
    return role


class Roles(APIView):
    permission_classes = [IsOwner]

    def get(self, request):
        roles = Role.objects.annotate(people_count=Count("people")).order_by("-is_owner", "name")
        return Response({"roles": [full(role) for role in roles], "permissions": PERMISSIONS})

    def post(self, request):
        return Response(full(fill_role(Role(), request.data)), status=201)


class OneRole(APIView):
    permission_classes = [IsOwner]

    def role(self, pk):
        role = get_object_or_404(Role, pk=pk)
        if role.is_owner:
            raise ValidationError({"detail": "The Owner role always has full access and cannot be changed."})
        return role

    def patch(self, request, pk):
        return Response(full(fill_role(self.role(pk), request.data)))

    @transaction.atomic
    def delete(self, request, pk):
        role = self.role(pk)
        people = role.people.count()
        if people:
            raise ValidationError({"detail": f"{people} {'person has' if people == 1 else 'people have'} this role. Give them another role first."})
        role.delete()
        return Response(status=204)
