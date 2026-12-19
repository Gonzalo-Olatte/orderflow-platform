"""Marca de un tenant: los colores, íconos, imágenes y textos con que se ve su panel.

Los tokens son los del contrato de ``docs/ui-spec.md`` (§3.1) y se nombran con su grupo, como
``colors.primary``. Todos son opcionales: el que el tenant no define toma el valor de
``DEFAULT_TOKENS``, la marca de OrderFlow. La única excepción es ``typography.heading_family``, que
sigue a la ``typography.font_family`` del tenant si él define solo esta última.

- **Colores:** ``#RRGGBB``; se guardan en mayúsculas.
- **Imágenes:** una URL ``https`` o una ruta del propio panel (empieza con ``/``), solo con
  caracteres que no pueden salirse de un atributo HTML ni de un ``url()`` de CSS. Nunca se descargan
  para revisarlas: pedir desde el servidor una URL ajena abriría el acceso a la red interna. Por eso
  el panel debe mostrarlas con ``<img>``, que no ejecuta los scripts de un SVG.
- **Fuentes:** una lista de familias de CSS, sin caracteres que puedan cerrar la declaración.
- **Contraste:** WCAG AA. Se mide sobre la marca completa, con los valores por defecto puestos:
  cambiar solo ``colors.text`` a blanco se rechaza, porque el fondo por defecto es casi blanco.

Un error informa todos los tokens con problemas, hasta ``MAX_PROBLEMS``.
"""

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from functools import partial
from types import MappingProxyType
from typing import Self

from audit_catalog.domain.errors import InvalidBrandError
from audit_catalog.domain.shown import shown
from audit_catalog.domain.tenant import TenantId

MAX_DISPLAY_NAME_LENGTH = 60
MAX_URL_LENGTH = 500
MAX_FONT_LENGTH = 200
MAX_PROBLEMS = 10
MIN_TEXT_CONTRAST = 4.5
MIN_GRAPHIC_CONTRAST = 3.0

_COLOR_PATTERN = re.compile(r"#[0-9A-Fa-f]{6}")
# Sin espacios, comillas, paréntesis, <, > ni barra invertida; sin usuario en la URL.
_URL_CHARS = r"[A-Za-z0-9._~:/?#@!$&*+,;=%-]"
_LABEL = r"[A-Za-z0-9](?:[A-Za-z0-9-]{0,61}[A-Za-z0-9])?"
_URL_PATTERN = re.compile(
    rf"https://{_LABEL}(?:\.{_LABEL})*(?::[0-9]{{1,5}})?(?:[/?#]{_URL_CHARS}*)?"
    rf"|/(?!/){_URL_CHARS}*"
)
# Rellenos del alfabeto coreano: Python los cuenta como letras, pero no se ven.
_BLANK_LETTERS = "\u115f\u1160\u3164\uffa0"
_FAMILY = (
    r"(?:-?[A-Za-z][A-Za-z0-9-]*(?: [A-Za-z][A-Za-z0-9-]*)*|'[A-Za-z0-9 -]+'|\"[A-Za-z0-9 -]+\")"
)
_FONT_PATTERN = re.compile(rf"{_FAMILY}(?:, ?{_FAMILY})*")

type Rule = Callable[[object], str]


def _text(raw: object) -> str:
    if not isinstance(raw, str):
        raise ValueError(f"debe ser texto: {shown(raw)}")
    return raw


def _display_name(raw: object) -> str:
    name = _text(raw).strip()
    visible = name.isprintable() and any(
        character.isalnum() and character not in _BLANK_LETTERS for character in name
    )
    if not visible or len(name) > MAX_DISPLAY_NAME_LENGTH:
        raise ValueError(
            f"debe tener de 1 a {MAX_DISPLAY_NAME_LENGTH} caracteres visibles: {shown(raw)}"
        )
    return name


def _color(raw: object) -> str:
    color = _text(raw)
    if not _COLOR_PATTERN.fullmatch(color):
        raise ValueError(f"debe ser un color #RRGGBB: {shown(raw)}")
    return color.upper()


def _image(raw: object) -> str:
    url = _text(raw)
    if len(url) > MAX_URL_LENGTH or not _URL_PATTERN.fullmatch(url):
        raise ValueError(
            f"debe ser una URL https o una ruta del panel, de hasta {MAX_URL_LENGTH} caracteres: "
            f"{shown(raw)}"
        )
    return url


def _font(raw: object) -> str:
    family = _text(raw)
    if len(family) > MAX_FONT_LENGTH or not _FONT_PATTERN.fullmatch(family):
        raise ValueError(
            f"debe ser una lista de fuentes de hasta {MAX_FONT_LENGTH} caracteres: {shown(raw)}"
        )
    return family


def _option(options: tuple[str, ...], raw: object) -> str:
    option = _text(raw)
    if option not in options:
        raise ValueError(f"debe ser {', '.join(options)}: {shown(raw)}")
    return option


RULES: Mapping[str, Rule | Mapping[str, Rule]] = {
    "display_name": _display_name,
    "colors": {
        "primary": _color,
        "on_primary": _color,
        "accent": _color,
        "background": _color,
        "surface": _color,
        "text": _color,
        "text_muted": _color,
        "border": _color,
        "success": _color,
        "warning": _color,
        "danger": _color,
        "info": _color,
        "on_status": _color,
        "focus_on_primary": _color,
    },
    "icons": {
        "logo": _image,
        "favicon": _image,
        "set": partial(_option, ("outlined", "rounded", "sharp")),
    },
    "images": {
        "empty_catalog": _image,
        "empty_orders": _image,
        "empty_cart": _image,
        "empty_timeline": _image,
        "error": _image,
    },
    "typography": {"font_family": _font, "heading_family": _font},
    "radius": partial(_option, ("none", "small", "medium", "large")),
    "scheme": partial(_option, ("light", "dark", "system")),
}

DEFAULT_TOKENS: Mapping[str, str] = MappingProxyType(
    {
        "display_name": "OrderFlow",
        "colors.primary": "#1F3A5F",
        "colors.on_primary": "#FFFFFF",
        "colors.accent": "#2F80ED",
        "colors.background": "#F5F7FA",
        "colors.surface": "#FFFFFF",
        "colors.text": "#1B2430",
        "colors.text_muted": "#5B6675",
        "colors.border": "#D9DEE5",
        "colors.success": "#1E7B45",
        "colors.warning": "#8A5A00",
        "colors.danger": "#B3261E",
        "colors.info": "#1F5FA8",
        "colors.on_status": "#FFFFFF",
        "colors.focus_on_primary": "#FFD166",
        "icons.logo": "/assets/brand/orderflow-logo.svg",
        "icons.favicon": "/assets/brand/orderflow-favicon.png",
        "icons.set": "outlined",
        "images.empty_catalog": "/assets/brand/empty-catalog.svg",
        "images.empty_orders": "/assets/brand/empty-orders.svg",
        "images.empty_cart": "/assets/brand/empty-cart.svg",
        "images.empty_timeline": "/assets/brand/empty-timeline.svg",
        "images.error": "/assets/brand/error.svg",
        "typography.font_family": "Inter, system-ui, sans-serif",
        "typography.heading_family": "Inter, system-ui, sans-serif",
        "radius": "medium",
        "scheme": "system",
    }
)

# Primer plano, fondo y contraste mínimo.
CONTRASTS: tuple[tuple[str, str, float], ...] = (
    ("colors.text", "colors.background", MIN_TEXT_CONTRAST),
    ("colors.text", "colors.surface", MIN_TEXT_CONTRAST),
    ("colors.text_muted", "colors.background", MIN_TEXT_CONTRAST),
    ("colors.text_muted", "colors.surface", MIN_TEXT_CONTRAST),
    ("colors.on_primary", "colors.primary", MIN_TEXT_CONTRAST),
    ("colors.on_status", "colors.success", MIN_TEXT_CONTRAST),
    ("colors.on_status", "colors.warning", MIN_TEXT_CONTRAST),
    ("colors.on_status", "colors.danger", MIN_TEXT_CONTRAST),
    ("colors.on_status", "colors.info", MIN_TEXT_CONTRAST),
    ("colors.success", "colors.surface", MIN_TEXT_CONTRAST),
    ("colors.warning", "colors.surface", MIN_TEXT_CONTRAST),
    ("colors.danger", "colors.surface", MIN_TEXT_CONTRAST),
    ("colors.info", "colors.surface", MIN_TEXT_CONTRAST),
    ("colors.accent", "colors.surface", MIN_GRAPHIC_CONTRAST),
    ("colors.focus_on_primary", "colors.primary", MIN_GRAPHIC_CONTRAST),
)


def _linear(channel: int) -> float:
    """Canal sRGB de 0 a 255 en intensidad lineal (hasta 10 es el tramo recto de la curva)."""
    value = channel / 255
    return value / 12.92 if channel <= 10 else ((value + 0.055) / 1.055) ** 2.4


def luminance(color: str) -> float:
    """Luminancia relativa de WCAG de un color ``#RRGGBB``."""
    red, green, blue = bytes.fromhex(color[1:])
    return 0.2126 * _linear(red) + 0.7152 * _linear(green) + 0.0722 * _linear(blue)


def contrast(one: str, other: str) -> float:
    """Contraste de WCAG entre dos colores, de 1 a 21."""
    first, second = luminance(one), luminance(other)
    return (max(first, second) + 0.05) / (min(first, second) + 0.05)


def _read(
    raw: object, rules: Mapping[str, Rule | Mapping[str, Rule]], prefix: str, problems: list[str]
) -> dict[str, str]:
    """Los tokens válidos de ``raw`` con su nombre completo; lo demás se anota en ``problems``."""
    if not isinstance(raw, Mapping):
        problems.append(f"{prefix.removesuffix('.') or 'marca'}: debe ser un objeto: {shown(raw)}")
        return {}
    tokens: dict[str, str] = {}
    for name, value in raw.items():
        rule = rules.get(name)
        if rule is None:
            problems.append(f"{prefix}{shown(name)}: token desconocido")
        elif isinstance(rule, Mapping):
            tokens |= _read(value, rule, f"{name}.", problems)
        else:
            try:
                tokens[f"{prefix}{name}"] = rule(value)
            except ValueError as error:
                problems.append(f"{prefix}{name}: {error}")
    return tokens


def _low_contrasts(tokens: Mapping[str, str]) -> list[str]:
    problems = []
    for foreground, background, minimum in CONTRASTS:
        ratio = contrast(tokens[foreground], tokens[background])
        if ratio < minimum:
            # Hacia abajo: 4.499 no debe leerse como 4.50.
            reached = math.floor(ratio * 100) / 100
            problems.append(
                f"{foreground}: contraste {reached:.2f}:1 sobre {background} "
                f"({tokens[foreground]} sobre {tokens[background]}), mínimo {minimum}:1"
            )
    return problems


def _require_none(problems: list[str]) -> None:
    if problems:
        listed = "; ".join(problems[:MAX_PROBLEMS])
        more = len(problems) - MAX_PROBLEMS
        raise InvalidBrandError(f"{listed}; y {more} más" if more > 0 else listed)


@dataclass(frozen=True, slots=True)
class Brand:
    """La marca de un tenant. ``own`` son solo los tokens que él definió.

    Una marca nueva se crea con ``create``, que la valida; la que ya está guardada se lee con
    ``restore``, que nunca falla.
    """

    tenant: TenantId
    own: Mapping[str, str]

    @classmethod
    def create(cls, tenant: TenantId, raw: object) -> Self:
        """Valida los tokens tal como llegan, agrupados (``{"colors": {"primary": ...}}``)."""
        problems: list[str] = []
        brand = cls(tenant, _read(raw, RULES, "", problems))
        _require_none(problems)
        _require_none(_low_contrasts(brand.tokens))
        return brand

    @classmethod
    def restore(cls, tenant: TenantId, raw: object) -> Self:
        """La marca guardada, aunque las reglas hayan cambiado desde entonces.

        Un token que ya no existe o cuyo valor ya no se admite se descarta y toma el valor por
        defecto. El contraste no se vuelve a medir.
        """
        return cls(tenant, _read(raw, RULES, "", []))

    @property
    def tokens(self) -> Mapping[str, str]:
        """Todos los tokens del contrato, con los valores por defecto en los que faltan."""
        tokens = {**DEFAULT_TOKENS, **self.own}
        if "typography.heading_family" not in self.own:
            tokens["typography.heading_family"] = tokens["typography.font_family"]
        return MappingProxyType(tokens)


def grouped(tokens: Mapping[str, str]) -> dict[str, str | dict[str, str]]:
    """Los tokens agrupados como en el contrato: ``colors.primary`` pasa a ``colors: {primary}``."""
    single: dict[str, str] = {}
    groups: dict[str, dict[str, str]] = {}
    for path, value in tokens.items():
        if "." in path:
            group, name = path.split(".")
            groups.setdefault(group, {})[name] = value
        else:
            single[path] = value
    return {**single, **groups}
