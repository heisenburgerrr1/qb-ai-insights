"""Minimal SOAP 1.1 handling for the QuickBooks Web Connector.

QBWC is a .NET client that posts SOAP envelopes to our AppURL. Every method
lives in the http://developer.intuit.com/ namespace. We parse the envelope
into (method_name, {param: value}) and build responses in the shape the
Intuit sample web service returns:

    <methodResponse xmlns="http://developer.intuit.com/">
        <methodResult>...</methodResult>
    </methodResponse>
"""
from __future__ import annotations

from xml.sax.saxutils import escape

from defusedxml import ElementTree as SafeET

QB_NS = "http://developer.intuit.com/"
SOAP_ENV_NS = "http://schemas.xmlsoap.org/soap/envelope/"


class SoapParseError(ValueError):
    pass


def _local(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def parse_envelope(body: bytes) -> tuple[str, dict[str, str]]:
    """Return (method, params). Values are plain text (XML already unescaped)."""
    try:
        root = SafeET.fromstring(body)
    except Exception as exc:  # defusedxml raises several exception types
        raise SoapParseError(f"Request is not valid XML: {exc}") from exc

    soap_body = next((el for el in root.iter() if _local(el.tag) == "Body"), None)
    if soap_body is None or len(soap_body) == 0:
        raise SoapParseError("SOAP Body is missing or empty")

    call = soap_body[0]
    params = {_local(child.tag): (child.text or "") for child in call}
    return _local(call.tag), params


def _envelope(inner: str) -> str:
    return (
        '<?xml version="1.0" encoding="utf-8"?>'
        f'<soap:Envelope xmlns:soap="{SOAP_ENV_NS}" '
        'xmlns:xsi="http://www.w3.org/2001/XMLSchema-instance" '
        'xmlns:xsd="http://www.w3.org/2001/XMLSchema">'
        f"<soap:Body>{inner}</soap:Body></soap:Envelope>"
    )


def build_response(method: str, result: str | int | list[str]) -> str:
    if isinstance(result, list):
        value = "".join(f"<string>{escape(str(item))}</string>" for item in result)
    else:
        value = escape(str(result))
    return _envelope(
        f'<{method}Response xmlns="{QB_NS}">'
        f"<{method}Result>{value}</{method}Result>"
        f"</{method}Response>"
    )


def build_fault(message: str) -> str:
    return _envelope(
        "<soap:Fault><faultcode>soap:Server</faultcode>"
        f"<faultstring>{escape(message)}</faultstring></soap:Fault>"
    )
