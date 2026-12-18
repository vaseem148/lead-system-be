from django.conf import settings


def no_store(get_response):
    """Every answer is for one person and their role, so no proxy (Vercel, a company network) may keep a copy."""

    def middleware(request):
        response = get_response(request)
        response.setdefault("Cache-Control", "no-store")
        return response

    return middleware


def visitor_address(get_response):
    """Puts the visitor's address from settings.VISITOR_HEADER where the limits look for it.

    Only the limits use it, never a permission: someone who skips Vercel can write anything in this header.
    That is why sign-in also has a limit per user name (accounts.auth.LoginNameRate)."""

    def middleware(request):
        visitor = settings.VISITOR_HEADER and request.headers.get(settings.VISITOR_HEADER, "").split(",")[0].strip()
        if visitor:
            request.META["HTTP_X_FORWARDED_FOR"] = visitor
        return get_response(request)

    return middleware
