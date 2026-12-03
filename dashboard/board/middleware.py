"""HTTP Basic auth with one shared password. Fails closed: no DASHBOARD_PASSWORD -> 503, nothing is served."""
import base64
import hmac

from django.conf import settings
from django.http import HttpResponse


class BasicAuthMiddleware:
    def __init__(self, get_response):
        self.get_response = get_response

    def __call__(self, request):
        if request.path == "/health" or request.path.startswith("/static/"):
            return self.get_response(request)
        if not settings.DASHBOARD_PASSWORD:
            return HttpResponse("Dashboard disabled: set DASHBOARD_PASSWORD in .env and recreate the container.",
                                status=503, content_type="text/plain")
        header = request.META.get("HTTP_AUTHORIZATION", "")
        if header.startswith("Basic "):
            try:
                _, _, supplied = base64.b64decode(header[6:]).decode().partition(":")
            except Exception:
                supplied = ""
            if hmac.compare_digest(supplied.encode(), settings.DASHBOARD_PASSWORD.encode()):
                return self.get_response(request)
        resp = HttpResponse("Authentication required", status=401, content_type="text/plain")
        resp["WWW-Authenticate"] = 'Basic realm="Finance-Agent", charset="UTF-8"'
        return resp
