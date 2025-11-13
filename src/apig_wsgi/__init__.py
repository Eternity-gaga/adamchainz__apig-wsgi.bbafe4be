from __future__ import annotations

import sys
import urllib
from base64 import b64decode
from base64 import b64encode
from collections import defaultdict
from collections.abc import Iterable
from collections.abc import Sequence
from io import BytesIO
from types import TracebackType
from typing import Any
from typing import Callable
from typing import Union
from urllib.parse import urlencode

from apig_wsgi.compat import WSGIApplication

__all__ = ("make_lambda_handler",)

DEFAULT_NON_BINARY_CONTENT_TYPE_PREFIXES: tuple[str, ...] = (
    "text/",
    "application/json",
    # application/problem+json - a draft standard for JSON error responses
    # https://datatracker.ietf.org/doc/html/draft-ietf-appsawg-http-problem-00#section-3
    "application/problem+json",
    # application/vnd.api+json - JSON:API specification
    # https://jsonapi.org/
    "application/vnd.api+json",
)

RESERVED_URI_CHARACTERS = r"!#$&'()*+,/:;=?@[]%"

_ExcInfoType = Union[
    tuple[type[BaseException], BaseException, TracebackType],
    tuple[None, None, None],
    None,
]


def make_lambda_handler(
    wsgi_app: WSGIApplication,
    binary_support: bool | None = None,
    non_binary_content_type_prefixes: Iterable[str] | None = None,
) -> Callable[[dict[str, Any], Any], dict[str, Any]]:
    """
    Turn a WSGI app callable into a Lambda handler function suitable for
    running on API Gateway.

    Parameters
    ----------
    wsgi_app : function
        WSGI Application callable
    binary_support : bool
        Whether to support returning APIG-compatible binary responses
    non_binary_content_type_prefixes : tuple of str
        Tuple of content type prefixes which should be considered "Non-Binary" when
        `binary_support` is True. This prevents apig_wsgi from unexpectedly encoding
        non-binary responses as binary.
    """
    if non_binary_content_type_prefixes is None:
        non_binary_prefixes_tuple = DEFAULT_NON_BINARY_CONTENT_TYPE_PREFIXES
    else:
        non_binary_prefixes_tuple = tuple(non_binary_content_type_prefixes)

    def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
        # ALB doesn't send a version, but requestContext will contain a key named 'elb'.
        if (
            "requestContext" in event
            and isinstance(event["requestContext"], dict)
            and "elb" in event["requestContext"]
        ):
            version = "alb"
        else:
            version = event.get("version", "1.0")

        if version in ("1.0", "alb"):
            # Binary support deafults 'off' on version 1
            event_binary_support = binary_support or False
            environ = get_environ_v1(
                event,
                context,
                encode_query_params=(version == "1.0"),
            )
            response: BaseResponse = V1Response(
                binary_support=event_binary_support,
                non_binary_content_type_prefixes=non_binary_prefixes_tuple,
                multi_value_headers=environ["apig_wsgi.multi_value_headers"],
            )
        elif version == "2.0":
            environ = get_environ_v2(event, context)
            response = V2Response(
                binary_support=True,
                non_binary_content_type_prefixes=non_binary_prefixes_tuple,
            )
        else:
            raise ValueError("Unknown version {!r}".format(event["version"]))
        result = wsgi_app(environ, response.start_response)
        response.consume(result)
        return response.as_apig_response()

    return handler


def get_environ_v1(event: dict[str, Any], context: Any, encode_query_params:
    bool) ->dict[str, Any]:
    """Create a WSGI environ dict from an API Gateway v1.0 event."""
    body = get_body(event)
    headers = event.get("headers", {}) or {}
    multi_value_headers = event.get("multiValueHeaders", {}) or {}
    query_string = event.get("queryStringParameters", {}) or {}
    multi_value_query_string = event.get("multiValueQueryStringParameters", {}) or {}

    # Combine single and multi-value headers
    all_headers = {}
    for key, value in headers.items():
        all_headers[key] = value
    for key, values in multi_value_headers.items():
        if values:
            all_headers[key] = values[-1]  # Use last value like HTTP standard

    # Build query string
    query_params = {}
    for key, value in query_string.items():
        query_params[key] = value
    for key, values in multi_value_query_string.items():
        if values:
            query_params[key] = values[-1]

    if encode_query_params:
        query_string = urlencode(query_params, safe=RESERVED_URI_CHARACTERS)
    else:
        query_string = "&".join(f"{k}={v}" for k, v in query_params.items())

    path_info = event.get("path", "")
    if not path_info:
        path_info = urllib.parse.unquote(event["pathParameters"]["proxy"], encoding="iso-8859-1")

    environ: dict[str, Any] = {
        "CONTENT_LENGTH": str(len(body)),
        "HTTP": "on",
        "PATH_INFO": urllib.parse.unquote(path_info, encoding="iso-8859-1"),
        "QUERY_STRING": query_string,
        "REQUEST_METHOD": event.get("httpMethod", "GET"),
        "SCRIPT_NAME": "",
        "SERVER_NAME": "",
        "SERVER_PORT": "",
        "SERVER_PROTOCOL": "HTTP/1.1",
        "wsgi.errors": sys.stderr,
        "wsgi.input": BytesIO(body),
        "wsgi.multiprocess": False,
        "wsgi.multithread": False,
        "wsgi.run_once": False,
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": headers.get("X-Forwarded-Proto", "http"),
        "apig_wsgi.multi_value_headers": bool(multi_value_headers),
    }

    # Set headers
    for key, value in all_headers.items():
        key = key.upper().replace("-", "_")
        if key == "CONTENT_TYPE":
            environ["CONTENT_TYPE"] = value.split(",")[-1]
        elif key == "HOST":
            environ["SERVER_NAME"] = value.split(",")[-1]
        elif key == "X_FORWARDED_PORT":
            environ["SERVER_PORT"] = value.split(",")[-1]
        elif key == "COOKIE":
            environ["HTTP_COOKIE"] = value
            continue
        environ["HTTP_" + key] = value

    # Set additional API Gateway context
    environ["apig_wsgi.request_context"] = event.get("requestContext", {})
    environ["apig_wsgi.full_event"] = event
    environ["apig_wsgi.context"] = context

    return environ


def get_environ_v2(event: dict[str, Any], context: Any) -> dict[str, Any]:
    body = get_body(event)
    headers = event["headers"]
    http = event["requestContext"]["http"]

    environ: dict[str, Any] = {
        "CONTENT_LENGTH": str(len(body)),
        "HTTP": "on",
        "HTTP_COOKIE": ";".join(event.get("cookies", ())),
        "PATH_INFO": urllib.parse.unquote(event["rawPath"], encoding="iso-8859-1"),
        "QUERY_STRING": event["rawQueryString"],
        "REMOTE_ADDR": http["sourceIp"],
        "REQUEST_METHOD": http["method"],
        "SCRIPT_NAME": "",
        "SERVER_NAME": "",
        "SERVER_PORT": "",
        "SERVER_PROTOCOL": http["protocol"],
        "wsgi.errors": sys.stderr,
        "wsgi.input": BytesIO(body),
        "wsgi.multiprocess": False,
        "wsgi.multithread": False,
        "wsgi.run_once": False,
        "wsgi.version": (1, 0),
        "wsgi.url_scheme": "http",
        # For backwards compatibility with apps upgrading from v1
        "apig_wsgi.multi_value_headers": False,
    }

    for key, raw_value in headers.items():
        key = key.upper().replace("-", "_")
        if key == "CONTENT_TYPE":
            environ["CONTENT_TYPE"] = raw_value.split(",")[-1]
        elif key == "HOST":
            environ["SERVER_NAME"] = raw_value.split(",")[-1]
        elif key == "X_FORWARDED_PROTO":
            environ["wsgi.url_scheme"] = raw_value.split(",")[-1]
        elif key == "X_FORWARDED_PORT":
            environ["SERVER_PORT"] = raw_value.split(",")[-1]
        elif key == "COOKIE":
            environ["HTTP_COOKIE"] += ";" + raw_value
            continue

        environ["HTTP_" + key] = raw_value

    environ["apig_wsgi.request_context"] = event["requestContext"]
    environ["apig_wsgi.full_event"] = event
    environ["apig_wsgi.context"] = context

    return environ


def get_body(event: dict[str, Any]) -> bytes:
    body: str = event.get("body", "") or ""
    if event.get("isBase64Encoded", False):
        return b64decode(body)
    return body.encode()


class BaseResponse:
    def __init__(self, *, binary_support: bool,
        non_binary_content_type_prefixes: tuple[str, ...]) -> None:
        self.binary_support = binary_support
        self.non_binary_content_type_prefixes = non_binary_content_type_prefixes
        self.status_code = 200
        self.headers: list[tuple[str, str]] = []
        self.body = BytesIO()
        self._started = False

    def start_response(self, status: str, response_headers: Sequence[tuple[str, str]], 
                      exc_info: _ExcInfoType = None) -> Callable[[bytes], int]:
        if exc_info is not None and self._started:
            raise exc_info[0].with_traceback(exc_info[1], exc_info[2])
        self._started = True
        
        # Parse status code from status string (e.g. "200 OK" -> 200)
        self.status_code = int(status.split()[0])
        self.headers = list(response_headers)
        
        return self.body.write

    def consume(self, result: Iterable[bytes]) -> None:
        for chunk in result:
            self.body.write(chunk)

    def _should_send_binary(self) -> bool:
        if not self.binary_support:
            return False
            
        content_type = self._get_content_type()
        if not content_type:
            return False
            
        return not any(
            content_type.startswith(prefix)
            for prefix in self.non_binary_content_type_prefixes
        )

    def _get_content_encoding(self) -> str:
        content_encoding = self._get_header("Content-Encoding")
        return content_encoding.lower() if content_encoding else ""

    def _get_content_type(self) -> str:
        content_type = self._get_header("Content-Type")
        if content_type:
            # Remove any parameters (e.g. charset=utf-8)
            return content_type.split(";")[0].strip().lower()
        return ""

    def _get_header(self, header_name: str) -> str | None:
        header_name_lower = header_name.lower()
        for name, value in self.headers:
            if name.lower() == header_name_lower:
                return value
        return None

    def as_apig_response(self) -> dict[str, Any]:
        raise NotImplementedError("Subclasses must implement as_apig_response")


class V1Response(BaseResponse):
    def __init__(self, *, multi_value_headers: bool, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.multi_value_headers = multi_value_headers

    def as_apig_response(self) -> dict[str, Any]:
        response: dict[str, Any] = {"statusCode": self.status_code}
        # Return multiValueHeaders as header if support is required
        if self.multi_value_headers:
            headers = defaultdict(list)
            for k, v in self.headers:
                headers[k].append(v)
            response["multiValueHeaders"] = dict(headers)
        else:
            response["headers"] = dict(self.headers)

        if self._should_send_binary():
            response["isBase64Encoded"] = True
            response["body"] = b64encode(self.body.getvalue()).decode("utf-8")
        else:
            response["isBase64Encoded"] = False
            response["body"] = self.body.getvalue().decode("utf-8")

        return response


class V2Response(BaseResponse):
    def as_apig_response(self) -> dict[str, Any]:
        response: dict[str, Any] = {
            "statusCode": self.status_code,
        }

        headers = {}
        cookies = []
        for key, value in self.headers:
            key_lower = key.lower()
            if key_lower == "set-cookie":
                cookies.append(value)
            else:
                headers[key_lower] = value

        response["cookies"] = cookies
        response["headers"] = headers

        if self._should_send_binary():
            response["isBase64Encoded"] = True
            response["body"] = b64encode(self.body.getvalue()).decode("utf-8")
        else:
            response["isBase64Encoded"] = False
            response["body"] = self.body.getvalue().decode("utf-8")

        return response
