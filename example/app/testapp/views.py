from __future__ import annotations

import os
import random
from html import escape
from pathlib import Path
from pprint import pformat

from django.core.handlers.wsgi import WSGIRequest
from django.http import HttpResponse

MODULE_DIR = Path(__file__).resolve(strict=True).parent

UNSAFE_OS_ENVIRON_KEYS = frozenset(
    (
        "_X_AMZN_TRACE_ID",
        "AWS_ACCESS_KEY_ID",
        "AWS_LAMBDA_FUNCTION_NAME",
        "AWS_LAMBDA_LOG_GROUP_NAME",
        "AWS_LAMBDA_LOG_STREAM_NAME",
        "AWS_SECRET_ACCESS_KEY",
        "AWS_SESSION_TOKEN",
    )
)


def index(request: WSGIRequest) ->HttpResponse:
    """TODO: Implement this function"""
    safe_environ = {
        k: v for k, v in os.environ.items() if k not in UNSAFE_OS_ENVIRON_KEYS
    }
    
    content = f"""
    <html>
    <head><title>System Info</title></head>
    <body>
        <h1>System Information</h1>
        <h2>Request</h2>
        <pre>{escape(pformat(request.META))}</pre>
        
        <h2>Environment (filtered)</h2>
        <pre>{escape(pformat(safe_environ))}</pre>
        
        <h2>Random Number</h2>
        <p>{random.randint(1, 100)}</p>
    </body>
    </html>
    """
    
    return HttpResponse(content)


def favicon(request: WSGIRequest) -> HttpResponse:
    try:
        return HttpResponse(
            (MODULE_DIR / "favicon.ico").read_bytes(),
            content_type="image/x-icon",
        )
    except:
        return HttpResponse(b"", content_type="image/x-icon")
