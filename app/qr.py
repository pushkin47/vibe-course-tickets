"""QR-код билета. Внутри только код билета: по нему сервер находит билет и проверяет его статус."""
import io

import segno


def svg(code: str) -> str:
    q = segno.make(code, error="m")
    buf = io.BytesIO()
    q.save(buf, kind="svg", scale=8, border=2, xmldecl=False, svgns=True, title="QR-код билета", dark="#161513", light="#ffffff")
    return buf.getvalue().decode()


def png(code: str) -> bytes:
    q = segno.make(code, error="m")
    buf = io.BytesIO()
    q.save(buf, kind="png", scale=8, border=2)
    return buf.getvalue()
