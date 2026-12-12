from __future__ import annotations

import os

from django.utils import timezone


def gate_context(request):
    gate_name = os.environ.get("GATE_NAME", "Mill Gate").strip() or "Mill Gate"
    now = timezone.localtime()
    return {
        "gate_name": gate_name,
        "current_datetime": now,
        "current_date": now.date(),
        "is_dashboard": request.resolver_match is not None
        and request.resolver_match.url_name == "dashboard",
    }
