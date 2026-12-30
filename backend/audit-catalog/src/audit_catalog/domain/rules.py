"""Reglas que comparten la marca del tenant y el catálogo.

Cada una devuelve el valor normalizado o lanza ``ValueError`` con el motivo. Quien la usa agrega el
nombre del dato y lo convierte en su propio error de dominio.

**Direcciones de imagen:** una URL ``https`` o una ruta del propio panel (empieza con ``/``), solo
con caracteres que no pueden salirse de un atributo HTML ni de un ``url()`` de CSS. Nunca se
descargan para revisarlas: pedir desde el servidor una URL ajena abriría el acceso a la red interna.
Por eso el panel debe mostrarlas con ``<img>``, que no ejecuta los scripts de un SVG.
"""

import re

from audit_catalog.domain.shown import shown

MAX_URL_LENGTH = 500

# Sin espacios, comillas, paréntesis, <, > ni barra invertida; sin usuario en la URL.
_URL_CHARS = r"[A-Za-z0-9._~:/?#@!$&*+,;=%-]"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_URL_PATTERN = re.compile(
    rf"https://{_LABEL}(?:\.{_LABEL})*(?::[0-9]{{1,5}})?(?:[/?#]{_URL_CHARS}*)?"
    rf"|/(?!/){_URL_CHARS}*"
)
# Rellenos del alfabeto coreano: Python los cuenta como letras, pero no se ven.
_BLANK_LETTERS = "\u115f\u1160\u3164\uffa0"


def text(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"debe ser texto: {shown(raw)}")
    return raw


def visible_text(maximum: int, raw: object) -> str:
    """Sin espacios a los extremos, con al menos una letra o dígito y sin caracteres de control."""
    clean = text(raw).strip()
    visible = clean.isprintable() and any(
        character.isalnum() and character not in _BLANK_LETTERS for character in clean
    )
    if not visible or len(clean) > maximum:
        raise ValueError(f"debe tener de 1 a {maximum} caracteres visibles: {shown(raw)}")
    return clean


def image_url(raw: object) -> str:
    url = text(raw)
    if len(url) > MAX_URL_LENGTH or not _URL_PATTERN.fullmatch(url):
        raise ValueError(
            f"debe ser una URL https o una ruta del panel, de hasta {MAX_URL_LENGTH} caracteres: "
            f"{shown(raw)}"
        )
    return url
